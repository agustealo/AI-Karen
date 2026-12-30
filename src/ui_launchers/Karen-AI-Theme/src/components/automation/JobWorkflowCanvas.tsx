"use client";

import React from "react";
import { canAddTask } from "./studioLibrary";
import { ArrowLeft, ArrowRight, CopyPlus, Layers, PanelLeft, PanelRight, Plus, Search, Trash2, Workflow } from "lucide-react";
import { DEFAULT_WORKFLOW_CAPABILITIES, type WorkflowCapabilitySet } from "@/components/automation/providerContracts";
import { StudioGraphCanvas } from "@/components/automation/StudioGraphCanvas";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import styles from "./StudioWorkspace.module.css";

export type JobCondition = { source_step: number; field: string; equals: boolean };

export type JobStepInputSource = { step: number; field: string; path?: string };

/** Typed value a step consumes from an earlier step's output (mirrors the saved backend contract). */
export type JobStepInput = {
  name: string;
  type: string;
  source: JobStepInputSource;
  required?: boolean;
};

export type CapabilityInputProperty = {
  type?: string;
  title?: string;
  description?: string;
  enum?: string[];
  default?: string | number | boolean | string[];
  minLength?: number;
  maxLength?: number;
  minimum?: number;
  maximum?: number;
  maxItems?: number;
  items?: { type?: string; minLength?: number; maxLength?: number };
};

export type CapabilityInputSchema = {
  type?: string;
  required?: string[];
  additionalProperties?: boolean;
  properties?: Record<string, CapabilityInputProperty>;
};

export type WorkflowTask = {
  id: string;
  name: string;
  step_kind?: "task" | "capability";
  capability_id?: string | null;
  provider_id?: string | null;
  config?: Record<string, unknown> | null;
  instructions?: string;
  primaryAgent?: string;
  when?: JobCondition | null;
  else_task_id?: string | null;
  inputs?: JobStepInput[];
};

export type TaskSchemaProperty = {
  type?: string;
  properties?: Record<string, TaskSchemaProperty>;
  items?: TaskSchemaProperty;
};

export type LibraryTask = WorkflowTask & {
  description?: string;
  availability?: "available" | "review" | "unavailable";
  acceptanceCriteria?: string;
  primaryAgentInstructions?: string;
  inputSchema?: CapabilityInputSchema | null;
  verificationContract?: { schema?: { required?: string[]; properties?: Record<string, TaskSchemaProperty> } };
};

function booleanFields(task?: LibraryTask) {
  const schema = task?.verificationContract?.schema;
  return Array.isArray(schema?.required) ? schema.required.filter(field =>
    typeof field === "string" && field.length > 0 && field.length <= 128 &&
    schema.properties?.[field]?.type === "boolean") : [];
}

const MAX_STRUCTURED_PATH_SEGMENTS = 3;
const MAX_STRUCTURED_PATHS = 32;
const INPUT_NAME_PATTERN = /^[A-Za-z][A-Za-z0-9_]*$/;
export const MAX_STEP_INPUTS = 8;
// Mirror of the saved backend binding rules: builtin fields fix the value type.
const BINDING_FIELD_TYPES: Record<string, string> = { answer: "string", sources: "array", citations: "array" };
const SUPPORTED_INPUT_TYPES = new Set(["string", "number", "boolean", "object", "array"]);

function normalizeSchemaType(valueType?: string) {
  if (!valueType) return null;
  return valueType === "integer" ? "number" : valueType;
}

/** Resolve a structured binding path against a task's verification contract, mirroring the saved backend walk. */
export function contractTypeAt(task: LibraryTask | undefined, path: string): string | null {
  let node: TaskSchemaProperty | undefined = task?.verificationContract?.schema;
  for (const part of path.split(".")) {
    if (!node || !part) return null;
    node = /^\d+$/.test(part) ? node.items : node.properties?.[part];
  }
  return node ? normalizeSchemaType(node.type) : null;
}

const pathSegments = (path: string) => path.split(".").length;

/** True for declared paths that select one list element, e.g. `report.evidence.0`.
 *  The element exists only when the runtime list is non-empty; availability is
 *  checked when the step runs, not from the declared schema alone. */
export function isElementPath(path: string): boolean {
  return /(^|\.)\d+$/.test(path);
}

/** Structured fields a source task contract declares, as selectable typed paths.
 *  Enumeration is bounded at every push and every deeper walk: a path never
 *  exceeds MAX_STRUCTURED_PATH_SEGMENTS segments (an array hop `.0` is a
 *  segment like any other) and no more than MAX_STRUCTURED_PATHS entries are
 *  returned, so the selector cannot exceed its own declared bounds. */
export function structuredContractPaths(task?: LibraryTask): { path: string; type: string }[] {
  const schema = task?.verificationContract?.schema;
  const found: { path: string; type: string }[] = [];
  const push = (path: string, valueType?: string) => {
    if (found.length >= MAX_STRUCTURED_PATHS) return false;
    const type = normalizeSchemaType(valueType);
    if (type && SUPPORTED_INPUT_TYPES.has(type)) found.push({ path, type });
    return found.length < MAX_STRUCTURED_PATHS;
  };
  const visit = (node: TaskSchemaProperty | undefined, prefix: string) => {
    if (!node?.properties) return;
    for (const [key, property] of Object.entries(node.properties)) {
      const path = prefix ? `${prefix}.${key}` : key;
      if (pathSegments(path) > MAX_STRUCTURED_PATH_SEGMENTS) continue;
      if (!push(path, property.type)) return;
      if (property.properties && pathSegments(path) < MAX_STRUCTURED_PATH_SEGMENTS) {
        visit(property, path);
        if (found.length >= MAX_STRUCTURED_PATHS) return;
      }
      if (!property.items) continue;
      const elementPath = `${path}.0`;
      if (pathSegments(elementPath) > MAX_STRUCTURED_PATH_SEGMENTS) continue;
      if (property.items.properties) {
        if (pathSegments(elementPath) < MAX_STRUCTURED_PATH_SEGMENTS) {
          visit(property.items, elementPath);
          if (found.length >= MAX_STRUCTURED_PATHS) return;
        }
      } else if (!push(elementPath, property.items.type)) return;
    }
  };
  visit(schema, "");
  return found;
}

function fieldLabel(field: string, path?: string) {
  if (field === "answer") return "Answer";
  if (field === "sources") return "Sources";
  if (field === "citations") return "Citations";
  if (field === "structured") return `structured · ${path || "?"}`;
  return field;
}

/** Advisory checks only. JobService resolves and authorizes every binding again at save time. */
export function inputProblemsForStep(
  step: WorkflowTask, index: number, steps: WorkflowTask[], byId: Map<string, LibraryTask>,
): string[] {
  const inputs = step.inputs ?? [];
  const problems: string[] = [];
  if (inputs.length > MAX_STEP_INPUTS) {
    problems.push(`At most ${MAX_STEP_INPUTS} input bindings are kept per step.`);
  }
  const seen = new Set<string>();
  inputs.forEach((input, position) => {
    const label = `Input ${input.name || position + 1}`;
    if (!input.name || input.name.length > 64 || !INPUT_NAME_PATTERN.test(input.name)) {
      problems.push(`${label} needs a name of letters, digits and underscores starting with a letter.`);
    }
    if (seen.has(input.name)) problems.push(`${label} repeats the name ${input.name}.`);
    seen.add(input.name);
    const source = input.source;
    if (!source || !Number.isInteger(source.step) || source.step < 0 || source.step >= index) {
      problems.push(`${label} must bind from an earlier step.`);
      return;
    }
    if (steps[source.step]?.when) {
      problems.push(`${label} cannot bind from a conditional step; its output depends on the branch.`);
    }
    if (source.field !== "structured" && source.path) {
      problems.push(`${label} cannot carry a path; only structured bindings resolve into a declared field.`);
    }
    if (source.path && source.path.length > 256) {
      problems.push(`${label} path is longer than the saved contract allows.`);
    }
    if (!(source.field in BINDING_FIELD_TYPES) && source.field !== "structured") {
      problems.push(`${label} binds from an output the runtime does not produce.`);
      return;
    }
    if (source.field === "structured") {
      if (!source.path) {
        problems.push(`${label} needs a structured field path.`);
      } else {
        const declared = contractTypeAt(byId.get(steps[source.step]?.id), source.path);
        if (!declared) {
          problems.push(`${label} path is not declared by the source task contract.`);
        } else if (declared !== input.type) {
          problems.push(`${label} type ${input.type} does not match the declared ${declared}.`);
        }
      }
    } else if (BINDING_FIELD_TYPES[source.field] !== input.type) {
      problems.push(`${label} of ${source.field} must be ${BINDING_FIELD_TYPES[source.field]}.`);
    }
    if (input.type && !SUPPORTED_INPUT_TYPES.has(input.type)) {
      problems.push(`${label} has an unsupported type.`);
    }
    if (step.step_kind === "capability") {
      if (input.name && input.name !== "query") {
        problems.push(`${label} cannot be consumed by this capability; only a string input named "query" is supported.`);
      } else if (input.type && input.type !== "string") {
        problems.push(`${label} for "query" must be a string.`);
      }
    }
  });
  return problems;
}

export function defaultConfigForSchema(schema?: CapabilityInputSchema | null): Record<string, unknown> {
  const defaults: Record<string, unknown> = {};
  for (const [key, prop] of Object.entries(schema?.properties ?? {})) {
    if (prop.default !== undefined) {
      defaults[key] = Array.isArray(prop.default) ? [...prop.default] : prop.default;
    } else if (prop.type === "string" && schema?.required?.includes(key)) {
      defaults[key] = "";
    }
  }
  return defaults;
}

/** Advisory schema check for capability step config; JobService re-validates on save and dispatch. */
export function capabilityConfigProblems(
  step: WorkflowTask,
  definition?: LibraryTask,
): string[] {
  if (step.step_kind !== "capability") return [];
  const schema = definition?.inputSchema;
  const config = (step.config && typeof step.config === "object" ? step.config : {}) as Record<string, unknown>;
  const problems: string[] = [];
  if (!schema?.properties) return problems;

  const required = new Set(schema.required ?? []);
  for (const [key, prop] of Object.entries(schema.properties)) {
    const label = prop.title || key;
    const value = config[key];
    const empty = value === undefined || value === null || value === "" || (Array.isArray(value) && value.length === 0);
    if (empty) {
      if (required.has(key)) problems.push(`${label} is required.`);
      continue;
    }
    if (prop.type === "string") {
      if (typeof value !== "string" || !value.trim()) {
        if (required.has(key)) problems.push(`${label} is required.`);
      } else {
        if (prop.maxLength !== undefined && value.trim().length > prop.maxLength) {
          problems.push(`${label} exceeds ${prop.maxLength} characters.`);
        }
        if (prop.enum && !prop.enum.includes(value)) {
          problems.push(`${label} must be one of ${prop.enum.join(", ")}.`);
        }
      }
    } else if (prop.type === "integer" || prop.type === "number") {
      const numeric = typeof value === "number" ? value : Number(value);
      if (!Number.isFinite(numeric) || (prop.type === "integer" && !Number.isInteger(numeric))) {
        problems.push(`${label} must be a valid ${prop.type}.`);
      } else {
        if (prop.minimum !== undefined && numeric < prop.minimum) {
          problems.push(`${label} must be at least ${prop.minimum}.`);
        }
        if (prop.maximum !== undefined && numeric > prop.maximum) {
          problems.push(`${label} must be at most ${prop.maximum}.`);
        }
      }
    } else if (prop.type === "array") {
      if (!Array.isArray(value)) {
        problems.push(`${label} must be a list.`);
      } else if (prop.maxItems !== undefined && value.length > prop.maxItems) {
        problems.push(`${label} exceeds ${prop.maxItems} items.`);
      }
    }
  }
  if (config.mode === "weather" && (
    config.time_range ||
    (Array.isArray(config.allowed_domains) && config.allowed_domains.length > 0) ||
    (Array.isArray(config.blocked_domains) && config.blocked_domains.length > 0)
  )) {
    problems.push("Weather mode does not support time range or domain filters.");
  }
  return problems;
}

// Advisory editor checks only. JobService resolves and authorizes both tasks and bindings again.
export function workflowIssues(steps: WorkflowTask[], library: LibraryTask[], qualified: boolean) {
  const byId = new Map(library.map(task => [task.id, task]));
  const unavailable = (id: string) => !byId.has(id) || !canAddTask(byId.get(id)!);
  return steps.map((step, index) => {
    if (step.step_kind === "capability") {
      const definition = byId.get(step.id);
      if (!definition || !canAddTask(definition)) {
        return "Remove this step. Its capability is unavailable.";
      }
      const configProblems = capabilityConfigProblems(step, definition);
      if (configProblems.length) return configProblems.join(" ");
      const inputProblems = inputProblemsForStep(step, index, steps, byId);
      if (inputProblems.length) return inputProblems.join(" ");
      return null;
    }
    if (unavailable(step.id)) return "Remove this step. Its task is missing or requires human review.";
    const condition = step.when;
    if (condition) {
      if (!qualified) return "Conditional execution is unavailable. Remove the condition or retry later.";
      const source = steps[condition.source_step];
      if (!source || condition.source_step >= index || source.when ||
          !booleanFields(byId.get(source.id)).includes(condition.field)) {
        return "Choose an earlier step with a required boolean output.";
      }
      if (!step.else_task_id || unavailable(step.else_task_id)) return "Choose an available task for the other outcome.";
    }
    const inputProblems = inputProblemsForStep(step, index, steps, byId);
    if (inputProblems.length) return inputProblems.join(" ");
    return null;
  });
}

function remapStepInputs(
  inputs: JobStepInput[] | undefined, mapStep: (step: number) => number,
): JobStepInput[] | undefined {
  if (!inputs?.length) return inputs;
  return inputs.map(input => ({ ...input, source: { ...input.source, step: mapStep(input.source.step) } }));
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
  capabilities?: WorkflowCapabilitySet;
};

/** The canvas represents the selected workflow provider's ordered steps and typed input bindings. */
export function JobWorkflowCanvas({ tasks, library, libraryState, onChange, onRetry, readOnly = false, startLabel = "Manual start", conditionsEnabled = false, capabilities = DEFAULT_WORKFLOW_CAPABILITIES }: Props) {
  const [selected, setSelected] = React.useState<number | null>(null);
  const [query, setQuery] = React.useState("");
  const [libraryVisible, setLibraryVisible] = React.useState(true);
  const [inspectorVisible, setInspectorVisible] = React.useState(true);
  const [compactPanel, setCompactPanel] = React.useState<"library" | "canvas" | "inspector">("canvas");
  const libraryPanelId = React.useId();
  const inspectorPanelId = React.useId();
  const canvasPanelId = React.useId();
  const librarySearchRef = React.useRef<HTMLInputElement>(null);
  const focusLibrary = React.useRef(false);
  const revealLibrary = () => {
    focusLibrary.current = true;
    setLibraryVisible(true);
    setCompactPanel("library");
  };
  React.useEffect(() => {
    if (focusLibrary.current && compactPanel === "library" && libraryVisible) {
      focusLibrary.current = false;
      librarySearchRef.current?.focus();
    }
  }, [compactPanel, libraryVisible]);
  const selectStep = (index: number) => { setSelected(index); setInspectorVisible(true); };
  const [addingInput, setAddingInput] = React.useState(false);
  const emptyDraft = { step: "", field: "", path: "", name: "", required: true };
  const [inputDraft, setInputDraft] = React.useState(emptyDraft);
  const [arrayDrafts, setArrayDrafts] = React.useState<Record<string, string>>({});
  const active = selected === null ? undefined : tasks[selected];
  const [availability, setAvailability] = React.useState("all");
  const matches = library.filter(task =>
    (availability === "all" || (availability === "available") === canAddTask(task)) &&
    [task.name, task.description, task.primaryAgent].some(value =>
      value?.toLowerCase().includes(query.trim().toLowerCase())));

  React.useEffect(() => {
    setAddingInput(false);
    setInputDraft(emptyDraft);
    setArrayDrafts({});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected]);

  const byId = new Map(library.map(task => [task.id, task]));
  const definition = active && byId.get(active.id);
  const alternate = active?.else_task_id ? byId.get(active.else_task_id) : undefined;
  const issues = !readOnly && libraryState === "ready" ? workflowIssues(tasks, library, conditionsEnabled) : [];
  const sources = selected === null ? [] : tasks.flatMap((task, index) =>
    index < selected && !task.when && booleanFields(byId.get(task.id)).length ? [{ task, index, fields: booleanFields(byId.get(task.id)) }] : []);
  // Binding sources accept any earlier unconditional step: answer, sources,
  // citations and contract-declared structured fields all flow to later steps.
  const bindSources = selected === null ? [] : tasks.flatMap((task, index) =>
    index < selected && !task.when ? [{ task, index }] : []);
  const draftSourceIndex = inputDraft.step === "" ? -1 : Number(inputDraft.step);
  const draftSourceTask = bindSources.find(item => item.index === draftSourceIndex)?.task;
  const draftSourceDefinition = draftSourceTask ? byId.get(draftSourceTask.id) : undefined;
  const draftStructuredPaths = draftSourceDefinition ? structuredContractPaths(draftSourceDefinition) : [];
  const draftType = !inputDraft.field ? null
    : inputDraft.field === "structured"
      ? contractTypeAt(draftSourceDefinition, inputDraft.path)
      : BINDING_FIELD_TYPES[inputDraft.field] ?? null;
  const draftUsableType = !!draftType && SUPPORTED_INPUT_TYPES.has(draftType);
  const draftNameValid = INPUT_NAME_PATTERN.test(inputDraft.name) && inputDraft.name.length <= 64 &&
    !(active?.inputs ?? []).some(input => input.name === inputDraft.name);
  const draftValid = inputDraft.step !== "" && !!inputDraft.field && draftUsableType &&
    (inputDraft.field !== "structured" || (!!inputDraft.path && !!contractTypeAt(draftSourceDefinition, inputDraft.path))) &&
    draftNameValid;
  const referenced = (index: number) => tasks.some(task =>
    task.when?.source_step === index || task.inputs?.some(input => input.source.step === index));
  const reorder = (order: number[]) => {
    const next = order.map(oldIndex => ({
      ...tasks[oldIndex],
      when: tasks[oldIndex].when
        ? { ...tasks[oldIndex].when!, source_step: order.indexOf(tasks[oldIndex].when!.source_step) }
        : tasks[oldIndex].when,
      inputs: remapStepInputs(tasks[oldIndex].inputs, step => order.indexOf(step)),
    }));
    const broken = next.some((task, index) =>
      (task.when && (task.when.source_step < 0 || task.when.source_step >= index)) ||
      task.inputs?.some(input => input.source.step < 0 || input.source.step >= index));
    if (broken) return false;
    onChange(next);
    return true;
  };
  const add = (task: LibraryTask) => {
    if (!canAddTask(task)) return;
    if (task.step_kind === "capability") {
      onChange([
        ...tasks,
        {
          id: task.id,
          name: task.name,
          step_kind: "capability",
          capability_id: task.capability_id || task.id,
          provider_id: task.provider_id || "karen-jobs",
          config: defaultConfigForSchema(task.inputSchema),
        },
      ]);
      selectStep(tasks.length);
      setCompactPanel("inspector");
      return;
    }
    onChange([...tasks, { id: task.id, name: task.name, primaryAgent: task.primaryAgent }]);
    selectStep(tasks.length);
    setCompactPanel("canvas");
  };
  const updateCapabilityConfigField = (fieldKey: string, value: unknown) => {
    if (selected === null) return;
    onChange(
      tasks.map((step, index) => {
        if (index !== selected) return step;
        const nextConfig: Record<string, unknown> = { ...(step.config ?? {}) };
        if (value === undefined || value === null || value === "" || (Array.isArray(value) && value.length === 0)) {
          delete nextConfig[fieldKey];
        } else {
          nextConfig[fieldKey] = value;
        }
        return { ...step, config: nextConfig };
      }),
    );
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
  const duplicate = () => {
    if (selected === null || !tasks[selected]) return;
    const next = [...tasks];
    next.splice(selected + 1, 0, {
      ...tasks[selected],
      ...(tasks[selected].config ? { config: { ...tasks[selected].config } } : {}),
      inputs: remapStepInputs(tasks[selected].inputs, step => step > selected ? step + 1 : step),
    });
    for (let index = selected + 2; index < next.length; index++) {
      const task = next[index];
      const condition = task.when;
      next[index] = {
        ...task,
        when: condition && condition.source_step > selected
          ? { ...condition, source_step: condition.source_step + 1 }
          : condition,
        inputs: remapStepInputs(task.inputs, step => step > selected ? step + 1 : step),
      };
    }
    onChange(next);
    setSelected(selected + 1);
  };
  const updateCondition = (when: JobCondition | null) => {
    if (selected !== null) onChange(tasks.map((task, index) => index === selected ? { ...task, when, else_task_id: when ? task.else_task_id : null } : task));
  };
  const removeInput = (name: string) => {
    if (selected === null) return;
    onChange(tasks.map((task, index) => index === selected
      ? { ...task, inputs: (task.inputs ?? []).filter(input => input.name !== name) }
      : task));
  };
  const saveInput = () => {
    if (selected === null || !draftValid || !draftType) return;
    const input: JobStepInput = {
      name: inputDraft.name,
      type: draftType,
      required: inputDraft.required,
      source: inputDraft.field === "structured"
        ? { step: draftSourceIndex, field: "structured", path: inputDraft.path }
        : { step: draftSourceIndex, field: inputDraft.field },
    };
    onChange(tasks.map((task, index) => index === selected
      ? { ...task, inputs: [...(task.inputs ?? []), input] }
      : task));
    setAddingInput(false);
    setInputDraft(emptyDraft);
  };
  const effectiveConditionsEnabled = conditionsEnabled && capabilities.supports_conditional_branching;
  const typedBindingsSupported = capabilities.supports_typed_bindings;
  const activeProblems = !readOnly && active && selected !== null
    ? inputProblemsForStep(active, selected, tasks, byId) : [];
  const activeCapabilityProblems = !readOnly && active && active.step_kind === "capability"
    ? capabilityConfigProblems(active, definition) : [];
  const activeIsCapability = active?.step_kind === "capability";

  return (
    <section aria-label="Workflow editor" className={`${styles.workspace} overflow-hidden rounded-xl border bg-card shadow-sm`}>
      <div className="flex flex-wrap items-center justify-between gap-3 border-b px-4 py-3">
        <div>
          <h3 className="font-semibold">Workflow canvas</h3>
          <p className="text-xs text-muted-foreground">{tasks.length ? `${tasks.length} steps · ${tasks.filter(step => step.when).length} conditions · ${tasks.reduce((count, step) => count + (step.inputs?.length ?? 0), 0)} input bindings` : "Choose the first task to run."}</p>
        </div>
        <div className={styles.desktopControls} aria-label="Workspace panels">
          {!readOnly && <Button type="button" size="sm" variant="ghost" aria-controls={libraryPanelId}
            aria-label="Toggle task library" aria-expanded={libraryVisible} onClick={() => setLibraryVisible(value => !value)}>
            <PanelLeft className="mr-1.5 size-4" /> Tasks
          </Button>}
          <Button type="button" size="sm" variant="ghost" aria-controls={inspectorPanelId}
            aria-label="Toggle step inspector" aria-expanded={inspectorVisible} onClick={() => setInspectorVisible(value => !value)}>
            <PanelRight className="mr-1.5 size-4" /> Inspector
          </Button>
        </div>
      </div>
      <div className={styles.compactControls} aria-label="Compact workspace panels">
        {!readOnly && <Button type="button" size="sm" variant={compactPanel === "library" ? "secondary" : "ghost"}
          aria-pressed={compactPanel === "library"} aria-controls={libraryPanelId} onClick={revealLibrary}>
          <Layers className="mr-1.5 size-4" /> Tasks
        </Button>}
        <Button type="button" size="sm" variant={compactPanel === "canvas" ? "secondary" : "ghost"}
          aria-pressed={compactPanel === "canvas"} aria-controls={canvasPanelId} onClick={() => setCompactPanel("canvas")}>
          <Workflow className="mr-1.5 size-4" /> Canvas
        </Button>
        <Button type="button" size="sm" variant={compactPanel === "inspector" ? "secondary" : "ghost"}
          aria-pressed={compactPanel === "inspector"} aria-controls={inspectorPanelId}
          onClick={() => { setInspectorVisible(true); setCompactPanel("inspector"); }}>
          <PanelRight className="mr-1.5 size-4" /> {selected === null ? "Inspector" : `Step ${selected + 1}`}
        </Button>
      </div>
      {issues.some(Boolean) && <div aria-label="Steps needing attention" className="space-y-1 border-b bg-muted/40 px-4 py-2">
        {issues.map((issue, index) => issue && <button key={index} type="button"
          className="block text-left text-sm underline underline-offset-4"
          onClick={() => { selectStep(index); setCompactPanel("inspector"); }}>Step {index + 1} · {issue}</button>)}
      </div>}
      <div className={styles.panels} data-compact-panel={readOnly && compactPanel === "library" ? "canvas" : compactPanel}
        data-library-visible={!readOnly && libraryVisible} data-inspector-visible={inspectorVisible}>
        {!readOnly && <aside id={libraryPanelId} aria-label="Saved task library" className={`${styles.library} min-w-0 space-y-3 p-3`}>
          <div>
            <h4 className="flex items-center gap-2 text-sm font-semibold"><Layers className="h-4 w-4" /> Saved tasks</h4>
            <p className="mt-1 text-xs text-muted-foreground">Choose an existing task definition or executable capability to add to this sequence.</p>
          </div>
          <div className="relative">
            <Search className="absolute left-2.5 top-3 h-4 w-4 text-muted-foreground" />
            <Input ref={librarySearchRef} aria-label="Search task library" placeholder="Search tasks" className="pl-8" value={query} onChange={e => setQuery(e.target.value)} />
          </div>
          {libraryState === "ready" && library.some(task => task.availability) && (
            <select aria-label="Filter task availability" className="w-full rounded-md border bg-background p-2 text-sm"
              value={availability} onChange={event => setAvailability(event.target.value)}>
              <option value="all">All saved tasks</option>
              <option value="available">Available</option>
              <option value="blocked">Unavailable or needs review</option>
            </select>
          )}
          {libraryState === "loading" ? <p role="status" className="text-sm text-muted-foreground">Loading tasks…</p> :
            libraryState === "unavailable" ? <div className="space-y-2"><p role="status" className="text-sm">Task library unavailable.</p><Button type="button" variant="outline" size="sm" onClick={onRetry}>Retry</Button></div> :
            matches.length === 0 ? <p className="text-sm text-muted-foreground">{query || availability !== "all" ? "No matching tasks." : "No saved capabilities available yet."}</p> :
            <div className="space-y-2">
              {matches.map(task => <div key={task.id} className="rounded-lg border bg-background p-2.5">
                <p className="break-words text-sm font-medium">{task.name}</p>
                {task.step_kind === "capability" && <p className="break-words text-xs text-muted-foreground">Capability · {task.capability_id || task.id}</p>}
                {task.primaryAgent && <p className="break-words text-xs text-muted-foreground">{task.primaryAgent}</p>}
                {task.description && <p className="mt-1 line-clamp-2 break-words text-xs text-muted-foreground">{task.description}</p>}
                {!!booleanFields(task).length && <p className="mt-1 break-words text-xs">Boolean outputs · {booleanFields(task).join(", ")}</p>}
                {task.availability === "available" && <p className="mt-1 text-xs text-muted-foreground">Available</p>}
                {task.availability === "unavailable" ? <p className="mt-1 text-xs">Unavailable for this workflow</p> :
                  task.availability === "review" || task.acceptanceCriteria?.trim() ?
                  <p className="mt-1 text-xs text-muted-foreground">Human review required. Run in Task Management.</p> :
                  <Button type="button" variant="outline" size="sm" className="mt-2" aria-label={`Add ${task.name}`} onClick={() => add(task)}><Plus className="mr-1 h-3 w-3" /> Add step</Button>}
              </div>)}
            </div>}
        </aside>}
        <div id={canvasPanelId} className={`${styles.canvas} flex min-w-0 flex-col bg-muted/20`}>
          <StudioGraphCanvas
            tasks={tasks}
            selectedIndex={selected ?? -1}
            onSelectStep={selectStep}
            onAddTask={readOnly ? undefined : revealLibrary}
            readOnly={readOnly}
            supportsGraphPositions={capabilities.supports_graph_positions}
            startLabel={startLabel}
            libraryById={byId}
          />
        </div>
        <aside id={inspectorPanelId} aria-label="Step inspector" className={`${styles.inspector} min-w-0 space-y-3 p-3`}>
          <h4 className="text-sm font-semibold">Step inspector</h4>
          {active && selected !== null ? <>
            <p className="break-words text-sm font-medium">Step {selected + 1} · {active.name}</p>
            {activeIsCapability ? (
              <p className="break-words text-xs text-muted-foreground">Capability · {active.capability_id || active.id}</p>
            ) : (
              <p className="text-xs text-muted-foreground">Agent: {active.primaryAgent || "Task default"}</p>
            )}
            {activeIsCapability ? (
              <div className="space-y-3" aria-label="Capability configuration">
                {definition?.description && <p className="text-xs text-muted-foreground">{definition.description}</p>}
                {definition?.inputSchema?.properties ? (
                  Object.entries(definition.inputSchema.properties).map(([fieldKey, prop]) => {
                    const isRequired = Boolean(definition.inputSchema?.required?.includes(fieldKey));
                    const inputId = `capability-field-${fieldKey}`;
                    const currentConfig = (active.config && typeof active.config === "object" ? active.config : {}) as Record<string, unknown>;
                    const currentValue = currentConfig[fieldKey];
                    const labelText = `${prop.title || fieldKey}${isRequired ? " *" : ""}`;

                    if (prop.enum && prop.enum.length > 0) {
                      return (
                        <div key={fieldKey} className="space-y-1">
                          <Label htmlFor={inputId}>{labelText}</Label>
                          <select
                            id={inputId}
                            disabled={readOnly}
                            className="w-full rounded-md border bg-background p-2 text-sm"
                            value={typeof currentValue === "string" ? currentValue : ""}
                            onChange={e => updateCapabilityConfigField(fieldKey, e.target.value)}
                          >
                            {!isRequired && <option value="">Default / none</option>}
                            {prop.enum.map(option => (
                              <option key={option} value={option}>{option}</option>
                            ))}
                          </select>
                          {prop.description && <p className="text-xs text-muted-foreground">{prop.description}</p>}
                        </div>
                      );
                    }

                    if (prop.type === "integer" || prop.type === "number") {
                      return (
                        <div key={fieldKey} className="space-y-1">
                          <Label htmlFor={inputId}>{labelText}</Label>
                          <Input
                            id={inputId}
                            type="number"
                            readOnly={readOnly}
                            min={prop.minimum}
                            max={prop.maximum}
                            step={prop.type === "integer" ? 1 : "any"}
                            value={currentValue === undefined || currentValue === null ? "" : String(currentValue)}
                            onChange={e => {
                              const raw = e.target.value.trim();
                              if (!raw) {
                                updateCapabilityConfigField(fieldKey, undefined);
                                return;
                              }
                              const parsed = prop.type === "integer" ? Number.parseInt(raw, 10) : Number(raw);
                              updateCapabilityConfigField(fieldKey, Number.isNaN(parsed) ? raw : parsed);
                            }}
                          />
                          {prop.description && <p className="text-xs text-muted-foreground">{prop.description}</p>}
                        </div>
                      );
                    }

                    if (prop.type === "array") {
                      const draftKey = `${selected}:${fieldKey}`;
                      const arrayText = draftKey in arrayDrafts
                        ? arrayDrafts[draftKey]
                        : (Array.isArray(currentValue) ? currentValue.join(", ") : "");
                      return (
                        <div key={fieldKey} className="space-y-1">
                          <Label htmlFor={inputId}>{labelText}</Label>
                          <Input
                            id={inputId}
                            readOnly={readOnly}
                            placeholder="example.com, news.example.org"
                            value={arrayText}
                            onChange={e => {
                              const raw = e.target.value;
                              setArrayDrafts(prev => ({ ...prev, [draftKey]: raw }));
                              const entries = raw
                                .split(/[,\n]/)
                                .map(item => item.trim())
                                .filter(Boolean);
                              updateCapabilityConfigField(fieldKey, entries);
                            }}
                            onBlur={() => {
                              setArrayDrafts(prev => {
                                if (!(draftKey in prev)) return prev;
                                const next = { ...prev };
                                delete next[draftKey];
                                return next;
                              });
                            }}
                          />
                          {prop.description && <p className="text-xs text-muted-foreground">{prop.description} (comma-separated)</p>}
                        </div>
                      );
                    }

                    return (
                      <div key={fieldKey} className="space-y-1">
                        <Label htmlFor={inputId}>{labelText}</Label>
                        <Input
                          id={inputId}
                          readOnly={readOnly}
                          maxLength={prop.maxLength}
                          required={isRequired}
                          value={typeof currentValue === "string" ? currentValue : ""}
                          onChange={e => updateCapabilityConfigField(fieldKey, e.target.value)}
                        />
                        {prop.description && <p className="text-xs text-muted-foreground">{prop.description}</p>}
                      </div>
                    );
                  })
                ) : (
                  <p className="text-xs text-muted-foreground">Configuration schema unavailable for this capability.</p>
                )}
                {activeCapabilityProblems.length > 0 && (
                  <p role="alert" className="break-words text-xs font-medium text-destructive">
                    {activeCapabilityProblems.join(" ")}
                  </p>
                )}
              </div>
            ) : (
              <>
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
              </>
            )}
            <div className="space-y-2">
              <Label>Step inputs</Label>
              {!!active.inputs?.length ? <ul className="space-y-2">
                {active.inputs.map(input => <li key={input.name} className="break-words rounded-lg border bg-muted/30 p-2 text-xs">
                  <span className="font-medium">{input.name}</span>
                  <span className="text-muted-foreground"> · {input.type} · {input.required === false ? "optional" : "required"}</span>
                  <span className="mt-1 block text-muted-foreground">← Step {input.source.step + 1} · {fieldLabel(input.source.field, input.source.path)}</span>
                  {!readOnly && <Button type="button" variant="ghost" size="sm" className="mt-1 h-7 px-2" aria-label={`Remove input ${input.name}`} onClick={() => removeInput(input.name)}>
                    <Trash2 className="mr-1 h-3 w-3" /> Remove input
                  </Button>}
                </li>)}
              </ul> : <p className="text-xs text-muted-foreground">{readOnly
                ? "No values are bound from earlier steps."
                : "Bind an earlier step's output to pass data into this step."}</p>}
              {activeProblems.length > 0 && <p role="alert" className="break-words text-xs font-medium text-destructive">{activeProblems.join(" ")}</p>}
              {!readOnly && typedBindingsSupported && !addingInput && (active.inputs?.length ?? 0) < MAX_STEP_INPUTS &&
                <Button type="button" variant="outline" size="sm" disabled={!bindSources.length}
                  onClick={() => setAddingInput(true)}><Plus className="mr-1 h-3 w-3" /> Add input</Button>}
              {!readOnly && typedBindingsSupported && !addingInput && (active.inputs?.length ?? 0) >= MAX_STEP_INPUTS &&
                <p className="text-xs text-muted-foreground">This step already binds the maximum of {MAX_STEP_INPUTS} inputs.</p>}
              {!readOnly && !typedBindingsSupported &&
                <p className="text-xs text-muted-foreground">Typed step input bindings are not supported by the active provider.</p>}
              {!readOnly && typedBindingsSupported && addingInput && <div className="space-y-2 rounded-lg border p-2">
                <div className="space-y-1">
                  <Label htmlFor="input-source-step">Bind from step</Label>
                  <select id="input-source-step" className="w-full rounded-md border bg-background p-2 text-sm" value={inputDraft.step}
                    onChange={e => setInputDraft({ ...emptyDraft, step: e.target.value, required: inputDraft.required, name: inputDraft.name })}>
                    <option value="">Choose an earlier step</option>
                    {bindSources.map(source => <option key={source.index} value={source.index}>Step {source.index + 1}: {source.task.name}</option>)}
                  </select>
                </div>
                {inputDraft.step !== "" && <div className="space-y-1">
                  <Label htmlFor="input-field">Step output</Label>
                  <select id="input-field" className="w-full rounded-md border bg-background p-2 text-sm"
                    value={inputDraft.field === "structured" ? `structured:${inputDraft.path}` : inputDraft.field}
                    onChange={e => {
                      const value = e.target.value;
                      if (value.startsWith("structured:")) {
                        setInputDraft({ ...inputDraft, field: "structured", path: value.slice("structured:".length) });
                      } else {
                        setInputDraft({ ...inputDraft, field: value, path: "" });
                      }
                    }}>
                    <option value="">Choose an output</option>
                    <option value="answer">Answer (text)</option>
                    <option value="sources">Sources (list)</option>
                    <option value="citations">Citations (list)</option>
                    {!!draftStructuredPaths.length && <optgroup label="Structured fields">
                      {draftStructuredPaths.map(item => <option key={item.path} value={`structured:${item.path}`}>
                        {item.path} ({item.type}{isElementPath(item.path) ? " · first item" : ""})
                      </option>)}
                    </optgroup>}
                  </select>
                </div>}
                {inputDraft.field !== "" && draftType && draftUsableType && <p className="text-xs text-muted-foreground">Value type · {draftType}</p>}
                {inputDraft.field !== "" && draftType && draftUsableType && <p className="text-xs text-muted-foreground">
                  Declared types describe the contract, not that a value exists. When the step runs, a missing
                  value stops the job if this input is required, or is skipped if it is optional
                  {inputDraft.field === "structured" && isElementPath(inputDraft.path) ? " — a list-element path binds only when the list has an item." : "."}
                </p>}
                <div className="space-y-1">
                  <Label htmlFor="input-name">Input name</Label>
                  <Input id="input-name" maxLength={64} placeholder="e.g. evidence" value={inputDraft.name}
                    aria-invalid={!inputDraft.name || draftNameValid ? undefined : true}
                    onChange={e => setInputDraft({ ...inputDraft, name: e.target.value })} />
                  <p className="text-xs text-muted-foreground">Letters, digits and underscores; starts with a letter.</p>
                </div>
                <div className="flex items-center gap-2">
                  <input id="input-required" type="checkbox" checked={inputDraft.required}
                    onChange={e => setInputDraft({ ...inputDraft, required: e.target.checked })} />
                  <Label htmlFor="input-required" className="text-xs font-normal">Required — stop the job if this value is missing</Label>
                </div>
                {inputDraft.field !== "" && !draftUsableType && <p role="alert" className="text-xs font-medium text-destructive">Choose a declared structured field with a supported type.</p>}
                {inputDraft.name !== "" && !draftNameValid && <p role="alert" className="text-xs font-medium text-destructive">This name is taken or invalid.</p>}
                <div className="flex gap-1">
                  <Button type="button" variant="outline" size="sm" disabled={!draftValid} onClick={saveInput}>Save input</Button>
                  <Button type="button" variant="ghost" size="sm" onClick={() => { setAddingInput(false); setInputDraft(emptyDraft); }}>Cancel</Button>
                </div>
                {inputDraft.step !== "" && <p className="text-xs text-muted-foreground">The bound value flows into this step when the job runs; raw values are not stored.</p>}
              </div>}
            </div>
            {!activeIsCapability && active.when && <div className="space-y-1 break-words rounded-lg border-l-2 border-primary bg-muted/40 p-3 text-xs">
              <p>When step {active.when.source_step + 1} returns <strong>{active.when.field} = {String(active.when.equals)}</strong>, run {active.name}.</p>
              <p>Otherwise run {alternate?.name || (active.else_task_id ? "the alternate task (details unavailable)" : "a task you choose below")}.</p>
              {alternate?.primaryAgent && <p>Alternate agent · {alternate.primaryAgent}</p>}
              <p>Missing or invalid output stops the job.</p>
              {!readOnly && active.instructions?.trim() && <p className="font-semibold">Your override applies to both tasks.</p>}
              {!readOnly && !effectiveConditionsEnabled && <Button type="button" variant="outline" size="sm" onClick={() => updateCondition(null)}>Remove condition</Button>}
            </div>}
            {!activeIsCapability && !readOnly && effectiveConditionsEnabled && <div className="space-y-2 rounded-lg border p-2">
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
                  {library.filter(task => task.step_kind !== "capability" && canAddTask(task)).map(task =>
                    <option key={task.id} value={task.id}>{task.name}</option>)}
                </select>
              </>}
              <p className="text-xs text-muted-foreground">{referenced(selected)
                ? "A later step depends on this step through a condition or an input binding. Remove that dependency before changing this step."
                : "Choose an earlier unconditional task with a required boolean output to branch."}</p>
            </div>}
            {!activeIsCapability && !readOnly && !conditionsEnabled && <p className="text-xs text-muted-foreground">
              Conditional steps are unavailable until the task runtime produces verified structured output.
            </p>}
            {!readOnly && <div className="flex flex-wrap gap-1">
              <Button type="button" variant="outline" size="sm" disabled={selected === 0 || active.when?.source_step === selected - 1} onClick={() => move(-1)}><ArrowLeft className="mr-1 h-3 w-3" /> Earlier</Button>
              <Button type="button" variant="outline" size="sm" disabled={selected === tasks.length - 1 || tasks[selected + 1]?.when?.source_step === selected} onClick={() => move(1)}>Later <ArrowRight className="ml-1 h-3 w-3" /></Button>
              <Button type="button" variant="outline" size="sm" onClick={duplicate}><CopyPlus className="mr-1 h-3 w-3" /> Duplicate</Button>
              <Button type="button" variant="ghost" size="sm" disabled={referenced(selected)} onClick={remove}><Trash2 className="mr-1 h-3 w-3" /> Remove</Button>
            </div>}
          </> : <p className="text-sm text-muted-foreground">Select a step to inspect its instructions, inputs and position.</p>}
        </aside>
      </div>
    </section>
  );
}
