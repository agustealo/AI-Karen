import type { LibraryTask } from "./JobWorkflowCanvas";

export type Discovery = {
  provider_id: string;
  capabilities: {
    capability_id: string;
    category: string;
    supported: boolean;
    requires_approval: boolean;
  }[];
};

// Native jobs persist task IDs. Never interpret another adapter's identifiers as native tasks.
export function projectLibrary(tasks: LibraryTask[], discovery: Discovery) {
  if (discovery?.provider_id !== "karen-jobs" || !Array.isArray(discovery.capabilities)) {
    throw new Error("Workflow discovery unavailable for native tasks.");
  }
  const descriptors = new Map<string, Discovery["capabilities"][number]>();
  for (const item of discovery.capabilities) {
    if (typeof item?.capability_id !== "string" || descriptors.has(item.capability_id)) {
      throw new Error("Invalid workflow capability identity.");
    }
    descriptors.set(item.capability_id, item);
  }
  return tasks.map(task => {
    const item = descriptors.get("karen.task." + task.id);
    const availability = task.acceptanceCriteria?.trim() || item?.requires_approval === true
      ? "review" as const
      : item?.category === "action" && item.supported === true && item.requires_approval === false
        ? "available" as const : "unavailable" as const;
    return { ...task, availability };
  });
}

export function canAddTask(task: LibraryTask) {
  return !task.acceptanceCriteria?.trim() && (task.availability === undefined || task.availability === "available");
}
