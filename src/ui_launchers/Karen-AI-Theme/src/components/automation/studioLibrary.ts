import type { CapabilityInputSchema, LibraryTask, TaskSchemaProperty } from "./JobWorkflowCanvas";

export type DiscoveryCapability = {
  capability_id: string;
  category: string;
  supported: boolean;
  requires_approval: boolean;
  display_name?: string;
  description?: string;
  input_schema?: CapabilityInputSchema;
  output_schema?: { required?: string[]; properties?: Record<string, TaskSchemaProperty> };
};

export type Discovery = {
  provider_id: string;
  capabilities: DiscoveryCapability[];
};

const NATIVE_CAPABILITY_PREFIX = "karen.capability.";

// Native jobs persist task IDs for saved tasks and explicit capability IDs for
// first-party capabilities. Never interpret another adapter's identifiers.
export function projectLibrary(tasks: LibraryTask[], discovery: Discovery): LibraryTask[] {
  if (discovery?.provider_id !== "karen-jobs" || !Array.isArray(discovery.capabilities)) {
    throw new Error("Workflow discovery unavailable for native tasks.");
  }
  const descriptors = new Map<string, DiscoveryCapability>();
  for (const item of discovery.capabilities) {
    if (typeof item?.capability_id !== "string" || descriptors.has(item.capability_id)) {
      throw new Error("Invalid workflow capability identity.");
    }
    descriptors.set(item.capability_id, item);
  }
  const projectedTasks: LibraryTask[] = tasks.map(task => {
    const item = descriptors.get("karen.task." + task.id);
    const availability = task.acceptanceCriteria?.trim() || item?.requires_approval === true
      ? "review" as const
      : item?.category === "action" && item.supported === true && item.requires_approval === false
        ? "available" as const : "unavailable" as const;
    return { ...task, availability };
  });

  const projectedCapabilities: LibraryTask[] = [];
  for (const item of discovery.capabilities) {
    if (!item.capability_id.startsWith(NATIVE_CAPABILITY_PREFIX)) continue;
    const availability = item.requires_approval === true
      ? "review" as const
      : item.category === "action" && item.supported === true && item.requires_approval === false
        ? "available" as const : "unavailable" as const;
    projectedCapabilities.push({
      id: item.capability_id,
      step_kind: "capability",
      capability_id: item.capability_id,
      provider_id: discovery.provider_id,
      name: item.display_name || item.capability_id,
      description: item.description || "",
      availability,
      inputSchema: item.input_schema,
      ...(item.output_schema ? { verificationContract: { schema: item.output_schema } } : {}),
    });
  }

  return [...projectedTasks, ...projectedCapabilities];
}

export function canAddTask(task: LibraryTask) {
  return !task.acceptanceCriteria?.trim() && (task.availability === undefined || task.availability === "available");
}
