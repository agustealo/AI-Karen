import { apiClient, type ApiPrincipalScope } from "@/lib/api";

export type AutomationProviderKind = "task_management" | "workflow_automation" | "scheduling";

export type WorkflowCapabilitySet = {
  supports_create: boolean;
  supports_read: boolean;
  supports_edit: boolean;
  supports_validate: boolean;
  supports_import: boolean;
  supports_export: boolean;
  supports_execute: boolean;
  supports_cancel: boolean;
  supports_resume: boolean;
  supports_scheduling: boolean;
  supports_human_approval: boolean;
  supports_typed_bindings: boolean;
  supports_conditional_branching: boolean;
  supports_graph_positions: boolean;
};

export type AutomationProviderEntry = {
  provider_id: string;
  kind: AutomationProviderKind;
  display_name: string;
  deployment: string;
  first_party: boolean;
  enabled: boolean;
  status: string;
  capabilities: Record<string, boolean>;
};

export type AutomationProviderSelection = {
  tenant_id: string;
  task_provider_id: string;
  workflow_provider_id: string;
  scheduler_provider_id: string;
  editor_id: string;
  revision: number;
};

export type AutomationProvidersResponse = {
  selection: AutomationProviderSelection;
  providers: AutomationProviderEntry[];
};

export type AutomationProviderState =
  | { status: "loading" }
  | { status: "ready"; data: AutomationProvidersResponse }
  | { status: "denied"; reason: string }
  | { status: "unavailable"; reason: string };

export const DEFAULT_WORKFLOW_CAPABILITIES: WorkflowCapabilitySet = {
  supports_create: true,
  supports_read: true,
  supports_edit: true,
  supports_validate: true,
  supports_import: true,
  supports_export: true,
  supports_execute: true,
  supports_cancel: false,
  supports_resume: false,
  supports_scheduling: true,
  supports_human_approval: false,
  supports_typed_bindings: true,
  supports_conditional_branching: true,
  supports_graph_positions: false,
};

export function activeWorkflowProvider(
  state: AutomationProviderState
): AutomationProviderEntry | null {
  if (state.status !== "ready") return null;
  const activeId = state.data.selection.workflow_provider_id;
  return (
    state.data.providers.find(
      (p) => p.kind === "workflow_automation" && p.provider_id === activeId
    ) ?? null
  );
}

export function activeTaskProvider(
  state: AutomationProviderState
): AutomationProviderEntry | null {
  if (state.status !== "ready") return null;
  const activeId = state.data.selection.task_provider_id;
  return (
    state.data.providers.find(
      (p) => p.kind === "task_management" && p.provider_id === activeId
    ) ?? null
  );
}

export function workflowCapabilitiesFor(
  state: AutomationProviderState
): WorkflowCapabilitySet {
  const provider = activeWorkflowProvider(state);
  if (!provider) return DEFAULT_WORKFLOW_CAPABILITIES;
  return {
    ...DEFAULT_WORKFLOW_CAPABILITIES,
    ...(provider.capabilities as Partial<WorkflowCapabilitySet>),
  };
}

export async function fetchAutomationProviders(scope?: ApiPrincipalScope): Promise<AutomationProviderState> {
  try {
    const res = await apiClient.get("/api/automation/providers", scope);
    if (
      res &&
      typeof res === "object" &&
      "selection" in res &&
      !!(res as AutomationProvidersResponse).selection &&
      (!scope || (res as AutomationProvidersResponse).selection.tenant_id === scope.tenant_id) &&
      Array.isArray((res as AutomationProvidersResponse).providers)
    ) {
      return { status: "ready", data: res as AutomationProvidersResponse };
    }
    return {
      status: "unavailable",
      reason: "Automation provider catalog returned an unexpected shape.",
    };
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    const status = (err as { status?: number } | null)?.status;
    if (
      status === 401 ||
      status === 403 ||
      msg.includes("403") ||
      msg.includes("401") ||
      msg.includes("explicit_tenant_required")
    ) {
      return {
        status: "denied",
        reason:
          "An explicit tenant workspace is required to inspect automation providers.",
      };
    }
    return {
      status: "unavailable",
      reason: "Automation provider catalog could not be reached.",
    };
  }
}
