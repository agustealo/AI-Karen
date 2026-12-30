"use client";

import React from "react";
import { apiClient, isCurrentApiPrincipalScope, type ApiPrincipalScope } from "@/lib/api";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { canAddTask } from "./studioLibrary";
import { inputProblemsForStep, MAX_STEP_INPUTS, type JobStepInput, type LibraryTask, type WorkflowTask } from "@/components/automation/JobWorkflowCanvas";

/**
 * @file JobTemplateImportDialog.tsx
 * @description Paste or load a portable job template (apiVersion 1 or 2),
 * map its task-name references to saved tasks in this workspace, and create a
 * new manual job through /api/automation/jobs/import-template. The backend
 * remains the authority for validation and eligibility; this dialog only
 * presents the contract and collects the mapping.
 */

type TemplateStep = {
  task: string;
  instructions?: string | null;
  when?: { source_step: number; field: string; equals: boolean } | null;
  else_task?: string | null;
  inputs?: JobStepInput[];
};

type InspectedTemplate = {
  document: Record<string, unknown>;
  name: string;
  description: string;
  trigger: string;
  version: 1 | 2;
  steps: TemplateStep[];
  references: string[];
};

type ImportedJob = { id: string; name: string; status: string; tasks?: unknown[] };

type Props = {
  scope: ApiPrincipalScope;
  tasks: LibraryTask[];
  onClose: () => void;
  onImported: (job: ImportedJob) => void;
};

export function isSupportedTemplateVersion(value: unknown): value is 1 | 2 {
  return value === 1 || value === 2;
}

// Presentation-level inspection only. The server revalidates the closed
// schema, version and eligibility before creating anything.
function inspectTemplate(raw: string): { template?: InspectedTemplate; error?: string } {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return { error: "The text is not valid JSON." };
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return { error: "A job template must be a JSON object." };
  }
  const document = parsed as Record<string, unknown>;
  if (document.kind !== "karen.job-template") return { error: "This document is not a Karen job template." };
  if (!isSupportedTemplateVersion(document.apiVersion)) return { error: `Unsupported template version: ${String(document.apiVersion)}` };
  const version = document.apiVersion;
  const name = typeof document.name === "string" ? document.name : "";
  const description = typeof document.description === "string" ? document.description : "";
  const trigger = typeof document.trigger === "string" ? document.trigger : "Manual Run";
  if (!name.trim() || !description.trim()) return { error: "The template name and description are required." };
  if (!Array.isArray(document.steps) || document.steps.length === 0) {
    return { error: "The template has no steps." };
  }
  const steps: TemplateStep[] = [];
  const references: string[] = [];
  const saw = (reference: string) => { if (!references.includes(reference)) references.push(reference); };
  for (const entry of document.steps) {
    if (typeof entry !== "object" || entry === null) return { error: "Every template step must be an object." };
    const step = entry as Record<string, unknown>;
    if (typeof step.task !== "string" || !step.task.trim()) return { error: "Every template step must reference a task name." };
    if (step.instructions !== undefined && step.instructions !== null &&
        (typeof step.instructions !== "string" || step.instructions.length > 4000)) {
      return { error: "Step instructions must be text of at most 4000 characters." };
    }
    let when: TemplateStep["when"] = null;
    if (step.when !== undefined && step.when !== null) {
      const candidate = step.when as Record<string, unknown>;
      if (typeof candidate !== "object" ||
          typeof candidate.source_step !== "number" || !Number.isInteger(candidate.source_step) || candidate.source_step < 0 ||
          typeof candidate.field !== "string" || !candidate.field.trim() ||
          typeof candidate.equals !== "boolean") {
        return { error: "A step condition must be a boolean output of an earlier step." };
      }
      when = { source_step: candidate.source_step, field: candidate.field, equals: candidate.equals };
    }
    let elseTask: string | null = null;
    if (step.else_task !== undefined && step.else_task !== null) {
      if (typeof step.else_task !== "string" || !step.else_task.trim()) {
        return { error: "An alternate task reference must be a name." };
      }
      elseTask = step.else_task;
    }
    if ((when && !elseTask) || (!when && elseTask)) {
      return { error: "A condition and its alternate task must be provided together." };
    }
    if (version === 1 && Object.prototype.hasOwnProperty.call(step, "inputs")) {
      return { error: "Template V1 cannot declare input bindings. Use a V2 template." };
    }
    const inputs: JobStepInput[] = [];
    if (step.inputs !== undefined && step.inputs !== null) {
      if (!Array.isArray(step.inputs) || step.inputs.length > MAX_STEP_INPUTS) {
        return { error: "Template input bindings must be a bounded list." };
      }
      for (const entry of step.inputs) {
        // Validate only what the preview needs; the original document is sent
        // to the server's closed StepInput contract without reconstruction.
        if (!entry || typeof entry !== "object" || Array.isArray(entry) ||
            typeof entry.name !== "string" || typeof entry.type !== "string" ||
            !entry.source || typeof entry.source !== "object" || Array.isArray(entry.source) ||
            !Number.isInteger(entry.source.step) || entry.source.step < 0 ||
            typeof entry.source.field !== "string" ||
            (entry.source.path != null && typeof entry.source.path !== "string") ||
            (entry.required !== undefined && typeof entry.required !== "boolean")) {
          return { error: "Every input binding must declare a name, type and source step/field." };
        }
        inputs.push({
          name: entry.name,
          type: entry.type,
          source: { step: entry.source.step, field: entry.source.field,
            ...(entry.source.path != null ? { path: entry.source.path } : {}) },
          required: entry.required ?? true,
        });
      }
    }
    steps.push({
      task: step.task, instructions: typeof step.instructions === "string" ? step.instructions : null,
      when, else_task: elseTask, inputs,
    });
    saw(step.task);
    if (elseTask) saw(elseTask);
  }
  return { template: { document, name, description, trigger, version, steps, references } };
}

export function JobTemplateImportDialog({ scope, tasks, onClose, onImported }: Props) {
  const [raw, setRaw] = React.useState("");
  const [inspected, setInspected] = React.useState<InspectedTemplate | null>(null);
  const [inspectError, setInspectError] = React.useState("");
  const [taskMap, setTaskMap] = React.useState<Map<string, string>>(() => new Map());
  const [name, setName] = React.useState("");
  const [description, setDescription] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [submitError, setSubmitError] = React.useState("");
  const fileInput = React.useRef<HTMLInputElement | null>(null);
  const pending = React.useRef(false);
  const rawRevision = React.useRef(0);
  const inspectedRevision = React.useRef<number | null>(null);
  const mounted = React.useRef(true);
  React.useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const savedTasks = tasks.filter(task => task.step_kind !== "capability");
  const selectable = savedTasks.filter(canAddTask);
  const selectableIds = new Set(selectable.map(task => task.id));
  const nameCounts = new Map<string, number>();
  for (const task of tasks) nameCounts.set(task.name, (nameCounts.get(task.name) ?? 0) + 1);

  // A changed document invalidates every derived mapping and override, even
  // before React has committed the new inspection state.
  const replaceRaw = (value: string) => {
    if (pending.current || !mounted.current || !isCurrentApiPrincipalScope(scope)) return;
    rawRevision.current += 1;
    inspectedRevision.current = null;
    setRaw(value);
    setInspected(null);
    setTaskMap(new Map());
    setName("");
    setDescription("");
    setInspectError("");
    setSubmitError("");
  };

  const inspect = () => {
    if (pending.current || !mounted.current || !isCurrentApiPrincipalScope(scope)) return;
    const result = inspectTemplate(raw);
    if (result.error || !result.template) {
      inspectedRevision.current = null;
      setInspected(null);
      setInspectError(result.error || "The template could not be read.");
      return;
    }
    setInspectError("");
    setSubmitError("");
    const defaults = new Map<string, string>();
    for (const reference of result.template.references) {
      // Never choose silently between multiple same-name task definitions.
      const exact = selectable.filter(task => task.name === reference);
      if (exact.length === 1 && nameCounts.get(reference) === 1) defaults.set(reference, exact[0].id);
    }
    setTaskMap(defaults);
    setName("");
    setDescription("");
    inspectedRevision.current = rawRevision.current;
    setInspected(result.template);
  };

  const loadFile = (file: File | undefined) => {
    if (!file || pending.current || !mounted.current || !isCurrentApiPrincipalScope(scope)) return;
    // Invalidate old text before reading; selecting a file is a new document.
    replaceRaw("");
    const revision = rawRevision.current;
    const current = () => mounted.current && !pending.current &&
      rawRevision.current === revision && isCurrentApiPrincipalScope(scope);
    const reader = new FileReader();
    reader.onload = () => {
      if (current()) replaceRaw(typeof reader.result === "string" ? reader.result : "");
    };
    reader.onerror = () => { if (current()) setInspectError("The file could not be read."); };
    reader.readAsText(file);
  };

  const missing = inspected ? inspected.references.filter(reference => {
    const id = taskMap.get(reference);
    return !id || !selectableIds.has(id);
  }) : [];

  // Reuse the editor's existing advisory binding checks against the actual
  // mapped local task contracts. Backend create remains the final authority.
  const mappedSteps: WorkflowTask[] = inspected && missing.length === 0
    ? inspected.steps.map(step => ({
        id: taskMap.get(step.task)!, name: step.task,
        when: step.when, inputs: step.inputs,
      }))
    : [];
  const libraryById = new Map(tasks.map(task => [task.id, task]));
  const bindingProblems = mappedSteps.flatMap((step, index) =>
    inputProblemsForStep(step, index, mappedSteps, libraryById)
      .map(problem => `Step ${index + 1}: ${problem}`));

  const create = async () => {
    if (!inspected || pending.current || missing.length || bindingProblems.length || inspectedRevision.current !== rawRevision.current ||
        !mounted.current || !isCurrentApiPrincipalScope(scope)) return;
    pending.current = true;
    setBusy(true);
    setSubmitError("");
    try {
      const saved = await apiClient.post<ImportedJob>("/api/automation/jobs/import-template", {
        template: inspected.document,
        task_map: Object.fromEntries(inspected.references.map(reference => [reference, taskMap.get(reference)!])),
        ...(name.trim() ? { name: name.trim() } : {}),
        ...(description.trim() ? { description: description.trim() } : {}),
      }, {}, scope);
      if (!mounted.current || !isCurrentApiPrincipalScope(scope)) return;
      if (!saved?.id || saved.status !== "Pending" || !Array.isArray(saved.tasks)) {
        setSubmitError("The import outcome could not be verified. Refresh the job list before trying again.");
        return;
      }
      onImported(saved);
    } catch (error) {
      if (!mounted.current || !isCurrentApiPrincipalScope(scope)) return;
      const response = error as { status?: number; message?: string; details?: { detail?: { code?: string; message?: string } } } | null;
      const code = response?.status ? response.details?.detail?.code : undefined;
      const message = code === "job_template_unsupported_version"
        ? "This template version is not supported by this workspace."
        : code === "job_template_unsafe_content"
        ? "The template contains forbidden content and was rejected."
        : code === "job_template_task_unresolved"
        ? "A template task has no mapping. Complete the mapping and try again."
        : code === "job_template_invalid"
        ? "The template does not satisfy the job contract."
        : code === "job_review_required"
        ? "A mapped task requires human review. Run it in Task Management instead."
        : code === "job_conditions_not_qualified"
        ? "This workspace cannot yet run conditional steps. Remove the condition or retry later."
        : "Template import failed: " + (response?.message || "the backend rejected the request.");
      setSubmitError(message);
    } finally {
      pending.current = false;
      if (mounted.current && isCurrentApiPrincipalScope(scope)) setBusy(false);
    }
  };

  return (
    <Dialog open onOpenChange={open => { if (!open && !busy) onClose(); }}>
      <DialogContent className="max-h-[90vh] w-[95vw] max-w-[95vw] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Import job template</DialogTitle>
          <DialogDescription>
            Paste or load a shared job template, map its task references to your saved tasks, and create a new manual job. Importing never schedules or runs anything.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          <div className="space-y-1.5">
            <Label htmlFor="template-json">Template JSON</Label>
            <Textarea id="template-json" rows={8} placeholder='{"kind": "karen.job-template", "apiVersion": 1, ...}'
              value={raw} disabled={busy} onChange={event => replaceRaw(event.target.value)} />
            <div className="flex items-center gap-2">
              <Button type="button" variant="outline" size="sm" onClick={inspect} disabled={busy || !raw.trim()}>Inspect template</Button>
              <input ref={fileInput} type="file" accept="application/json,.json" className="hidden"
                aria-label="Choose template file" disabled={busy} onChange={event => { loadFile(event.target.files?.[0]); event.target.value = ""; }} />
              <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => fileInput.current?.click()}>Load from file</Button>
            </div>
            {inspectError && <p role="alert" className="text-sm text-destructive">{inspectError}</p>}
          </div>

          {inspected && (
            <>
              <div className="space-y-2 rounded-lg border p-3">
                <p className="text-sm font-medium">{inspected.name}</p>
                <p className="text-xs text-muted-foreground">{inspected.description}</p>
                <p className="text-xs text-muted-foreground">Template V{inspected.version} · {inspected.steps.length} steps · imports as manual</p>
                <ul className="space-y-1 text-xs">
                  {inspected.steps.map((step, index) => (
                    <li key={index}>
                      Step {index + 1}: {step.task}
                      {step.instructions?.trim() ? " · instructions override" : ""}
                      {step.when ? ` · if step ${step.when.source_step + 1} returns ${step.when.field} = ${String(step.when.equals)}, otherwise ${step.else_task}` : ""}
                      {!!step.inputs?.length && (
                        <ul className="mt-1 space-y-1 pl-4 text-muted-foreground">
                          {step.inputs.map((input, inputIndex) => (
                            <li key={inputIndex}>
                              {input.name} ({input.type}, {input.required === false ? "optional" : "required"}) · from step {input.source.step + 1}: {input.source.field}{input.source.path ? `.${input.source.path}` : ""}
                            </li>
                          ))}
                        </ul>
                      )}
                    </li>
                  ))}
                </ul>
              </div>

              <div className="space-y-2">
                <p className="text-sm font-medium">Map template tasks to your saved tasks</p>
                {inspected.references.map(reference => (
                  <div key={reference} className="space-y-1">
                    <Label htmlFor={`map-${reference}`}>{reference}</Label>
                    <select id={`map-${reference}`} className="w-full rounded-md border bg-background p-2 text-sm"
                      value={taskMap.get(reference) || ""} disabled={busy}
                      onChange={event => setTaskMap(current => new Map(current).set(reference, event.target.value))}>
                      <option value="">Choose a saved task…</option>
                      {tasks.map(task => (
                        <option key={task.id} value={task.id}
                          disabled={!canAddTask(task)}>
                          {task.name}{(nameCounts.get(task.name) ?? 0) > 1 ? ` (${task.id})` : ""}{task.acceptanceCriteria?.trim() || task.availability === "review" ? " (human review required)" : !canAddTask(task) ? " (unavailable)" : ""}
                        </option>
                      ))}
                    </select>
                  </div>
                ))}
                {missing.length > 0 && (
                  <p role="alert" className="text-sm text-destructive">Map every template task before creating: {missing.join(", ")}</p>
                )}
                {!!bindingProblems.length && (
                  <ul role="alert" className="space-y-1 text-sm text-destructive">
                    {bindingProblems.map((problem, index) => <li key={index}>{problem}</li>)}
                  </ul>
                )}
              </div>

              <div className="grid gap-4 md:grid-cols-2">
                <div className="space-y-1.5">
                  <Label htmlFor="import-name">Job name (optional override)</Label>
                  <Input id="import-name" placeholder={inspected.name} value={name} disabled={busy}
                    onChange={event => setName(event.target.value)} />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="import-description">Description (optional override)</Label>
                  <Input id="import-description" placeholder={inspected.description} value={description} disabled={busy}
                    onChange={event => setDescription(event.target.value)} />
                </div>
              </div>
            </>
          )}

          {submitError && (
            <Alert variant="destructive">
              <AlertTitle>Import notice</AlertTitle>
              <AlertDescription>{submitError}</AlertDescription>
            </Alert>
          )}

          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>Cancel</Button>
            <Button type="button" onClick={() => void create()}
              disabled={!inspected || busy || missing.length > 0 || bindingProblems.length > 0}>
              {busy ? "Creating…" : "Create job from template"}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
