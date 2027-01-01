"use client";

import React, { useCallback } from "react";
import useAuth from "@/lib/useAuth";
import { apiClient, captureApiPrincipalScope, isCurrentApiPrincipalScope, type ApiPrincipalScope } from "@/lib/api";
import { AutomationListNotice } from "@/components/automation/AutomationListNotice";
import { AutomationWorkflowHeader } from "@/components/automation/AutomationWorkflowHeader";
import { Card, CardContent, CardDescription, CardHeader, CardTitle, CardFooter } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Workflow, PlusCircle, Trash2, Info, Play, Bot, Network, CalendarClock, Download } from "lucide-react";
import { JobScheduleDialog } from "@/components/automation/JobScheduleDialog";
import { JobTemplateImportDialog, isSupportedTemplateVersion } from "@/components/automation/JobTemplateImportDialog";
import { projectLibrary, type Discovery } from "./studioLibrary";
import { JobWorkflowCanvas, workflowIssues, type WorkflowTask, type JobCondition, type JobStepInput, type LibraryTask } from "@/components/automation/JobWorkflowCanvas";
import { StudioWorkflowToolbar } from "@/components/automation/StudioWorkflowToolbar";
import { JobLastRunRecord, type JobBindingReceipt, type JobStepResult } from "@/components/automation/JobLastRunRecord";
import { activeTaskProvider, activeWorkflowProvider, fetchAutomationProviders, workflowCapabilitiesFor, type AutomationProviderState } from "@/components/automation/providerContracts";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";

type JobEvidence = {
  job_id: string;
  state: "not_running" | "legacy_unreconciled" | "expired_unreconciled" | "lease_active" | "abandoned";
  observed_at: string;
  claim_expires_at: string | null;
  coverage: "current_claim_only" | "unavailable" | "abandoned_attempt";
  reconciliation_revision?: string | null;
  steps: Array<{
    step_index: number;
    state: "runtime_completed" | "runtime_unsuccessful" | "dispatch_without_result" | "no_recorded_dispatch";
    runtime_status: string | null;
    step_accepted?: boolean | null;
    machine_verification?: { status: "not_configured" | "passed" | "failed"; independently_verified: false } | null;
  }>;
  independently_verified: false;
};

const evidenceStates: Record<JobEvidence["state"], string> = {
  not_running: "No current running claim",
  legacy_unreconciled: "Legacy execution requires reconciliation",
  expired_unreconciled: "Execution lease expired; reconciliation required",
  lease_active: "Execution lease active",
  abandoned: "Interrupted attempt abandoned; external effects unverified",
};

const stepEvidenceStates: Record<JobEvidence["steps"][number]["state"], string> = {
  runtime_completed: "Runtime completion observed",
  runtime_unsuccessful: "Unsuccessful runtime result observed",
  dispatch_without_result: "Dispatch recorded; outcome unknown",
  no_recorded_dispatch: "No recorded dispatch",
};

interface Job {
  id: string;
  name: string;
  description: string;
  tasks?: JobTask[];
  trigger?: string;
  status?: string;
  revision?: string | null;
  created_at?: string;
  last_acceptance_failure?: "JobReviewRequired" | "JobVerificationFailed" | "JobVerificationContractInvalid" | null;
  last_results?: JobStepResult[] | null;
}

interface JobTask {
  step_kind?: "task" | "capability";
  task_id?: string | null;
  capability_id?: string | null;
  provider_id?: string | null;
  config?: Record<string, unknown> | null;
  name?: string | null;
  primaryAgent?: string | null;
  instructions?: string | null;
  review_required?: boolean | null;
  when?: JobCondition | null;
  else_task_id?: string | null;
  inputs?: JobStepInput[] | null;
}

function isStepReferenceMissing(task: JobTask): boolean {
  return task.step_kind === "capability" ? !task.capability_id : !task.task_id;
}

function hasCapabilitySteps(job: Job): boolean {
  return Boolean(job.tasks?.some(task => task.step_kind === "capability"));
}

function serializeWorkflowStep(task: WorkflowTask) {
  if (task.step_kind === "capability") {
    return {
      step_kind: "capability" as const,
      provider_id: task.provider_id || "karen-jobs",
      capability_id: task.capability_id || task.id,
      config: task.config ?? {},
      ...(task.inputs && task.inputs.length ? { inputs: task.inputs } : {}),
    };
  }
  return {
    task_id: task.id,
    instructions: task.instructions,
    ...(task.inputs && task.inputs.length ? { inputs: task.inputs } : {}),
    ...(task.when ? { when: task.when, else_task_id: task.else_task_id } : {}),
  };
}

function sameJobDefinition(left: Job, right: Job): boolean {
  return left.id === right.id && left.revision === right.revision &&
    left.name === right.name && left.description === right.description &&
    left.trigger === right.trigger &&
    JSON.stringify(left.tasks ?? []) === JSON.stringify(right.tasks ?? []);
}

function jobTasksToWorkflow(job: Job): WorkflowTask[] {
  return (job.tasks || []).map((task, index) => {
    if (task.step_kind === "capability") {
      return {
        id: task.capability_id || `unavailable-capability-${index}`,
        step_kind: "capability",
        capability_id: task.capability_id,
        provider_id: task.provider_id || "karen-jobs",
        config: task.config ? { ...task.config } : {},
        name: task.name || task.capability_id || "Unavailable capability",
        inputs: task.inputs && task.inputs.length ? task.inputs : undefined,
      };
    }
    return {
      id: task.task_id || `unavailable-${index}`,
      name: task.name || "Unavailable task",
      instructions: task.instructions || "",
      primaryAgent: task.primaryAgent || undefined,
      when: task.when,
      else_task_id: task.else_task_id,
      inputs: task.inputs && task.inputs.length ? task.inputs : undefined,
    };
  });
}

type Task = LibraryTask;
/**
 * @file SequencesPage.tsx
 * @description Page for creating and managing multi-step Jobs (formerly Sequences) via /api/automation/jobs.
 */
export default function SequencesPage() {
  const auth = useAuth();
  const { isAuthenticated, isLoading, user } = auth;
  const captured = !isLoading && isAuthenticated && user?.tenant_id && user.user_id
    ? captureApiPrincipalScope(user.tenant_id, user.user_id) : null;
  const scope = captured && isCurrentApiPrincipalScope(captured) ? captured : null;
  // Remount before rendering any previous owner's private workspace, including
  // same-account reauthentication. A passive effect reset is not enough.
  const key = scope ? JSON.stringify([scope.tenant_id, scope.user_id, scope.revision]) : "signed-out";
  return <PrincipalJobsPage key={key} auth={auth} principalScope={scope} />;
}

function PrincipalJobsPage({ auth, principalScope }: {
  auth: ReturnType<typeof useAuth>;
  principalScope: ApiPrincipalScope | null;
}) {
  const { isLoading: isAuthLoading, user } = auth;
  const isAuthenticated = principalScope !== null;
  const scope = React.useRef(principalScope).current; // immutable for this keyed instance
  const principal = isAuthenticated && user?.tenant_id && user.user_id
    ? JSON.stringify([user.tenant_id, user.user_id]) : "";
  const principalRef = React.useRef(principal);
  principalRef.current = principal;
  const mounted = React.useRef(true);
  React.useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const isWorkspaceCurrent = useCallback(() =>
    mounted.current && !!scope && isCurrentApiPrincipalScope(scope), [scope]);
  const executionRequests = React.useRef(new Set<string>());
  const [pendingRuns, setPendingRuns] = React.useState<ReadonlySet<string>>(new Set());
  const [runNotice, setRunNotice] = React.useState<{ scope: ApiPrincipalScope; jobId: string; message: string; retryKey?: string; revision?: string | null } | null>(null);
  const runKey = (id: string) => JSON.stringify([principal, id]);
  const abandoning = React.useRef(new Set<string>());
  const [pendingAbandonments, setPendingAbandonments] = React.useState<ReadonlySet<string>>(new Set());
  const exporting = React.useRef(new Set<string>());
  const [pendingExports, setPendingExports] = React.useState<ReadonlySet<string>>(new Set());
  const exportPreviewRef = React.useRef<{ scope: ApiPrincipalScope; contents: string; slug: string } | null>(null);
  const [exportPreview, setExportPreview] = React.useState<typeof exportPreviewRef.current>(null);
  const [exportReviewed, setExportReviewed] = React.useState(false);
  const reviewedRef = React.useRef(false);
  const [templateNotice, setTemplateNotice] = React.useState<{ scope: ApiPrincipalScope; message: string } | null>(null);
  const [importOpen, setImportOpen] = React.useState(false);
  const [providerState, setProviderState] = React.useState<AutomationProviderState>({ status: "loading" });
  const [studioJob, setStudioJob] = React.useState<Job | null>(null);
  const [libraryOpen, setLibraryOpen] = React.useState(true);
  const [executionDrawerOpen, setExecutionDrawerOpen] = React.useState(false);
  const [editName, setEditName] = React.useState("");
  const [editDescription, setEditDescription] = React.useState("");
  const [editTasks, setEditTasks] = React.useState<WorkflowTask[]>([]);
  const [editorActivity, setEditorActivity] = React.useState<"saving" | "reloading" | "refreshing" | null>(null);
  const editorRequest = React.useRef<symbol | null>(null);
  const editorGeneration = React.useRef(0);
  const deleting = React.useRef(false);
  const [deletingJob, setDeletingJob] = React.useState(false);
  const editorBusy = !!editorActivity || deletingJob;
  const [editConflict, setEditConflict] = React.useState<{
    kind: "revision" | "unverified" | "reload";
    message: string;
  } | null>(null);
  const evidenceRevision = React.useRef(0);
  const [evidence, setEvidence] = React.useState<{
    scope: ApiPrincipalScope; jobId: string; loading: boolean;
    result?: JobEvidence; error?: string;
  } | null>(null);
  const jobsRevision = React.useRef(0);
  const tasksRevision = React.useRef(0);
  const conditionsRevision = React.useRef(0);
  const [jobsOwner, setJobsOwner] = React.useState<string | null>(null);
  const [conditionsQualified, setConditionsQualified] = React.useState(false);
  const [formOwner, setFormOwner] = React.useState(principal);
  const creating = React.useRef(new Set<string>());
  const [creatingOwners, setCreatingOwners] = React.useState<ReadonlySet<string>>(new Set());
  const [tasksOwner, setTasksOwner] = React.useState<string | null>(null);
  const [jobs, setJobs] = React.useState<Job[]>([]);
  const [scheduleTarget, setScheduleTarget] = React.useState<{ job: Job; scope: ApiPrincipalScope } | null>(null);
  const [previewId, setPreviewId] = React.useState<string | null>(null);
  const [availableTasks, setAvailableTasks] = React.useState<Task[]>([]);
  const [isLoading, setIsLoading] = React.useState(true);
  const [jobsFetchError, setJobsFetchError] = React.useState(false);
  const [isTasksLoading, setIsTasksLoading] = React.useState(true);
  const [errorMsg, setErrorMsg] = React.useState("");

  // State for the creation form
  const [jobName, setJobName] = React.useState("");
  const [jobDescription, setJobDescription] = React.useState("");


  const fetchJobs = useCallback(async (requestScope = scope) => {
    const owner = principal;
    const current = () => isWorkspaceCurrent() && principalRef.current === owner &&
      !!requestScope && isCurrentApiPrincipalScope(requestScope);
    const revision = ++jobsRevision.current;
    if (!owner) {
      setJobs([]); setJobsOwner(null); setJobsFetchError(false);
      setErrorMsg("Sign in to manage jobs."); setIsLoading(false);
      return;
    }
    if (!requestScope || !current()) return;
    setIsLoading(true); setJobsOwner(null); setJobsFetchError(false); setErrorMsg("");
    try {

      if (!current() || jobsRevision.current !== revision) return;
      const data = await apiClient.get<Job[]>("/api/automation/jobs/", requestScope);
      if (!current() || jobsRevision.current !== revision) return;
      if (!Array.isArray(data)) throw new Error("Invalid job list from backend.");
      setJobs(data); setJobsOwner(owner);
      return data;
    } catch (error) {
      if (!current() || jobsRevision.current !== revision) return;
      setJobs([]); setJobsOwner(owner); setJobsFetchError(true);
      setErrorMsg(error instanceof Error ? error.message : "Failed to fetch jobs.");
    } finally {
      if (current() && jobsRevision.current === revision) setIsLoading(false);
    }
  }, [principal, scope, isWorkspaceCurrent]);

  const fetchTasks = useCallback(async () => {
    const owner = principal;
    if (principalRef.current !== owner) return;
    const revision = ++tasksRevision.current;
    if (!owner) {
      setAvailableTasks([]); setTasksOwner(null); setIsTasksLoading(false);
      return;
    }
    if (!scope || !isWorkspaceCurrent()) return;
    setIsTasksLoading(true); setTasksOwner(null);
    try {

      if (!isWorkspaceCurrent() || principalRef.current !== owner || tasksRevision.current !== revision) return;
      const [data, discovery] = await Promise.all([
        apiClient.get<Task[]>("/api/tasks/", scope),
        apiClient.get<Discovery>("/api/automation/providers/capabilities", scope),
      ]);
      if (!isWorkspaceCurrent() || principalRef.current !== owner || tasksRevision.current !== revision) return;
      if (!Array.isArray(data)) throw new Error("Invalid task list from backend.");
      setAvailableTasks(projectLibrary(data, discovery)); setTasksOwner(owner);
    } catch (error) {
      if (!isWorkspaceCurrent() || principalRef.current !== owner || tasksRevision.current !== revision) return;
      setAvailableTasks([]); setTasksOwner(null);
      console.error("Failed to fetch tasks for sequences", error);
    } finally {
      if (isWorkspaceCurrent() && principalRef.current === owner && tasksRevision.current === revision) setIsTasksLoading(false);
    }
  }, [principal, scope, isWorkspaceCurrent]);

  const fetchCapabilities = useCallback(async () => {
    const owner = principal;
    if (principalRef.current !== owner) return;
    const revision = ++conditionsRevision.current;
    if (!owner || !scope || !isWorkspaceCurrent()) { setConditionsQualified(false); return; }
    try {
      const data = await apiClient.get<{ conditionContractsQualified?: boolean }>("/api/automation/stats/", scope);
      if (!isWorkspaceCurrent() || principalRef.current !== owner || conditionsRevision.current !== revision) return;
      setConditionsQualified(data?.conditionContractsQualified === true);
    } catch {
      // Fail closed: an unverifiable runtime must not expose a conditional surface.
      if (!isWorkspaceCurrent() || principalRef.current !== owner || conditionsRevision.current !== revision) return;
      setConditionsQualified(false);
    }
  }, [principal, scope, isWorkspaceCurrent]);

  React.useEffect(() => {
    if (isAuthLoading) return;
    void fetchJobs(); void fetchTasks(); void fetchCapabilities();
    return () => { jobsRevision.current += 1; tasksRevision.current += 1; conditionsRevision.current += 1; };
  }, [isAuthLoading, fetchJobs, fetchTasks, fetchCapabilities]);

  React.useEffect(() => {
    setScheduleTarget(null);
    setPreviewId(null);
    setFormOwner(principal);
    setNewJobTasks([]); setJobName(""); setJobDescription("");
    setConditionsQualified(false);
    setImportOpen(false);
    setTemplateNotice(null);

  }, [principal]);

  const verifiedJobs = isWorkspaceCurrent() && !!principal && jobsOwner === principal;
  const verifiedTasks = isWorkspaceCurrent() && !!principal && tasksOwner === principal;
  const visibleTasks = verifiedTasks ? availableTasks : [];

  // State for the task list
  const [newJobTasks, setNewJobTasks] = React.useState<WorkflowTask[]>([]);
  const visibleJobTasks = formOwner === principal ? newJobTasks : [];
  const invalidSteps = workflowIssues(visibleJobTasks, visibleTasks, conditionsQualified).some(Boolean);

  const inspectExecution = async (id: string) => {
    if (!verifiedJobs || !scope || !isWorkspaceCurrent()) return;
    const revision = ++evidenceRevision.current;
    const current = () => isWorkspaceCurrent() && evidenceRevision.current === revision && isCurrentApiPrincipalScope(scope);
    setEvidence({ scope, jobId: id, loading: true });
    try {

      if (!current()) return;
      const result = await apiClient.get<JobEvidence>(
        `/api/automation/jobs/${encodeURIComponent(id)}/interruption-evidence`, scope,
      );
      if (!current()) return;
      if (result.job_id !== id || !(result.state in evidenceStates) ||
          !Array.isArray(result.steps) || result.independently_verified !== false ||
          !result.steps.every(step => step.state in stepEvidenceStates &&
            (!step.machine_verification || (step.machine_verification.independently_verified === false &&
              ["not_configured", "passed", "failed"].includes(step.machine_verification.status))))) {
        throw new Error("Invalid execution evidence");
      }
      setEvidence({ scope, jobId: id, loading: false, result });
    } catch {
      if (current()) setEvidence({ scope, jobId: id, loading: false,
        error: "Execution evidence is unavailable. No recovery decision has been made." });
    }
  };

  const abandonInterruption = async (id: string) => {
    if (!verifiedJobs || !isWorkspaceCurrent() || evidence?.jobId !== id || !isCurrentApiPrincipalScope(evidence.scope) ||
        evidence.result?.state !== "expired_unreconciled" ||
        !evidence.result.reconciliation_revision) return;
    const { scope, result } = evidence;
    const key = runKey(id);
    if (abandoning.current.has(key)) return;
    if (!confirm("Abandon this interrupted attempt? Prior external effects may already have occurred. This permanently blocks execution of this job definition and does not undo any effects.")) return;
    abandoning.current.add(key);
    setPendingAbandonments(new Set(abandoning.current));
    const revision = ++evidenceRevision.current;
    const current = () => isWorkspaceCurrent() && isCurrentApiPrincipalScope(scope) && evidenceRevision.current === revision;
    setEvidence({ scope, jobId: id, loading: true });
    try {

      if (!current()) return;
      await apiClient.post(`/api/automation/jobs/${encodeURIComponent(id)}/abandon-interruption`,
        { expected_revision: result.reconciliation_revision, acknowledge_unknown_effects: true }, {}, scope);
      if (!current()) return;
      await fetchJobs(scope);
      if (current()) await inspectExecution(id);
    } catch {
      if (current()) setEvidence({ scope, jobId: id, loading: false,
        error: "Abandonment outcome is unverified. Refresh job status and inspect evidence before another decision." });
    } finally {
      abandoning.current.delete(key);
      if (isWorkspaceCurrent()) setPendingAbandonments(new Set(abandoning.current));
    }
  };

  const handleDeleteJob = async (id: string) => {
    if (!principal || !verifiedJobs) {
      setErrorMsg("Sign in to manage jobs.");
      return;
    }
    if (!scope || !isWorkspaceCurrent() || editorRequest.current || deleting.current) return;
    const message = studioJob?.id === id && isStudioEditDirty
      ? "Delete this workflow and discard its unsaved changes?"
      : "Are you sure you want to delete this job?";
    if (!confirm(message)) return;
    deleting.current = true;
    setDeletingJob(true);
    const actionPrincipal = principal;
    const generation = editorGeneration.current;
    try {
      if (!isWorkspaceCurrent() || principalRef.current !== actionPrincipal) return;
      await apiClient.delete(`/api/automation/jobs/${encodeURIComponent(id)}`, undefined, {}, scope);
      if (!isWorkspaceCurrent() || principalRef.current !== actionPrincipal) return;
      if (studioJob?.id === id && editorGeneration.current === generation && !editorRequest.current) resetStudioEditor();
      void fetchJobs(scope);
    } catch (err: unknown) {
      if (!isWorkspaceCurrent() || principalRef.current !== actionPrincipal) return;
      alert("Failed to delete job: " + (err instanceof Error ? err.message : String(err)));
    } finally {
      deleting.current = false;
      if (isWorkspaceCurrent()) setDeletingJob(false);
    }
  };

  const handleExecuteJob = async (id: string, revision?: string | null, retryKey?: string) => {
    if (savedActionBlocked(id)) return;
    if (!principal || !verifiedJobs) {
      setErrorMsg("Sign in to manage jobs.");
      return;
    }
    if (!scope || !isWorkspaceCurrent() || editorRequest.current || deleting.current) return;
    const job = jobs.find(item => item.id === id);
    if (!user?.tenant_id || !user.user_id || !job || ["Running", "Abandoned"].includes(job.status ?? "") ||
        job.tasks?.some(task => task.review_required || isStepReferenceMissing(task))) return;
    const actionPrincipal = principal;
    const current = () => isWorkspaceCurrent() && principalRef.current === actionPrincipal && isCurrentApiPrincipalScope(scope);
    const key = runKey(id);
    if (executionRequests.current.has(key)) return;
    executionRequests.current.add(key);
    setPendingRuns(new Set(executionRequests.current));
    setRunNotice(null);
    let idempotencyKey = retryKey;
    try {
      idempotencyKey ??= globalThis.crypto.randomUUID();

      if (!current()) return;
      await apiClient.post(`/api/automation/jobs/${encodeURIComponent(id)}/execute`,
        { idempotency_key: idempotencyKey, ...(revision ? { expected_revision: revision } : {}) }, {}, scope);
      if (!current()) return;
      await fetchJobs(scope);
    } catch (error: unknown) {
      if (!current()) return;
      const response = error as { status?: number; details?: { detail?: { code?: string; message?: string } } } | null;
      const consumed = response?.status === 409 &&
        response.details?.detail?.code === "execution_request_consumed";
      const acceptanceCode = response?.status === 409 ? response.details?.detail?.code : undefined;
      const acceptanceMessage = acceptanceCode === "job_revision_conflict"
        ? "Workflow changed. Refresh and review the latest version before running."
        : acceptanceCode === "job_reference_recovery_required"
        ? "Sequence not started: its saved task references must be recovered."
        : acceptanceCode === "workflow_capability_unavailable"
          ? `Sequence stopped: ${response?.details?.detail?.message || "A required workflow capability is unavailable."}`
          : acceptanceCode === "job_review_required"
            ? "Sequence stopped: a saved task requires human review. Run that task in Task Management. Earlier steps may already have executed."
            : acceptanceCode === "job_verification_failed"
              ? "Sequence stopped: required machine verification failed. Later steps were not executed."
              : acceptanceCode === "job_verification_contract_invalid"
                ? "Sequence stopped: a saved task's verification contract is invalid. Correct its definition before running again."
                : undefined;
      setRunNotice({ scope, jobId: id, revision,
        retryKey: consumed || acceptanceMessage ? undefined : idempotencyKey,
        message: consumed
          ? "The original job request is already consumed. No additional execution was started"
          : acceptanceMessage ?? (idempotencyKey
            ? "Job execution outcome is unverified. Check the saved job status or retry the same request."
            : "A secure execution request identity could not be created. No execution request was sent.") });
      await fetchJobs(scope);
    } finally {
      executionRequests.current.delete(key);
      if (isWorkspaceCurrent()) setPendingRuns(new Set(executionRequests.current));
    }
  };

  const handleExportTemplate = async (job: Job) => {
    if (savedActionBlocked(job.id)) return;
    if (!verifiedJobs || !scope || !isWorkspaceCurrent()) return;
    const key = runKey(job.id);
    if (exporting.current.size || exportPreviewRef.current) return;
    exporting.current.add(key);
    setPendingExports(new Set(exporting.current));
    setTemplateNotice(null);
    try {
      const template = await apiClient.get<Record<string, unknown>>(
        `/api/automation/jobs/${encodeURIComponent(job.id)}/template`, scope,
      );
      if (!isWorkspaceCurrent() || !isCurrentApiPrincipalScope(scope)) return;
      if (!template || template.kind !== "karen.job-template" || !isSupportedTemplateVersion(template.apiVersion) ||
          !Array.isArray(template.steps) || template.steps.length === 0) {
        setTemplateNotice({ scope, message: `The template for ${job.name} could not be verified. Nothing was downloaded.` });
        return;
      }
      const slug = (typeof template.name === "string" && template.name ? template.name : job.name)
        .toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || "job";
      const preview = { scope, contents: JSON.stringify(template, null, 2), slug };
      exportPreviewRef.current = preview;
      reviewedRef.current = false;
      setExportReviewed(false);
      setExportPreview(preview);
    } catch {
      if (isWorkspaceCurrent() && isCurrentApiPrincipalScope(scope)) {
        setTemplateNotice({ scope, message: `The template for ${job.name} could not be exported. Nothing was downloaded.` });
      }
    } finally {
      exporting.current.delete(key);
      if (isWorkspaceCurrent()) setPendingExports(new Set(exporting.current));
    }
  };

  const closeExportPreview = () => {
    exportPreviewRef.current = null;
    reviewedRef.current = false;
    setExportPreview(null);
    setExportReviewed(false);
  };

  const downloadReviewedTemplate = () => {
    const preview = exportPreviewRef.current;
    if (!preview || !reviewedRef.current || !isWorkspaceCurrent() ||
        !isCurrentApiPrincipalScope(preview.scope)) return;
    // Consume the reviewed snapshot synchronously so repeated clicks cannot
    // download a different payload or initiate multiple downloads.
    closeExportPreview();
    try {
      const url = URL.createObjectURL(new Blob([preview.contents], { type: "application/json" }));
      try {
        const link = window.document.createElement("a");
        link.href = url;
        link.download = `${preview.slug}.job-template.json`;
        window.document.body.appendChild(link);
        try { link.click(); } finally { link.remove(); }
      } finally {
        URL.revokeObjectURL(url);
      }
    } catch {
      setTemplateNotice({ scope: preview.scope, message: "The template could not be downloaded." });
    }
  };

  const handleImported = (imported: { id: string; name: string; status: string }) => {
    if (!scope || !isWorkspaceCurrent()) return;
    setImportOpen(false);
    setTemplateNotice({ scope, message: `Imported job ${imported.name} as a new manual definition. It is not scheduled and has not run.` });
    void fetchJobs(scope);
  };

  const handleCreateJob = async () => {
    if (!principal || !verifiedTasks || formOwner !== principal || !scope || !isWorkspaceCurrent()) {
      setErrorMsg("Sign in to manage jobs.");
      return;
    }
    if (!jobName.trim() || !jobDescription.trim()) {
      setErrorMsg("A job name and description are required.");
      return;
    }
    if (invalidSteps) {
      setErrorMsg("Resolve the highlighted steps before saving.");
      return;
    }
    if (visibleJobTasks.length === 0) {
      setErrorMsg("Add at least one saved task to the job.");
      return;
    }

    const actionPrincipal = principal;
    if (creating.current.has(actionPrincipal)) return;
    creating.current.add(actionPrincipal);
    setCreatingOwners(new Set(creating.current));
    setErrorMsg("");
    try {

      if (!isWorkspaceCurrent() || principalRef.current !== actionPrincipal) return;
      await apiClient.post('/api/automation/jobs/', {
        name: jobName,
        description: jobDescription,
        tasks: visibleJobTasks.map(serializeWorkflowStep),
        trigger: "Manual Run"
      }, {}, scope);
      if (!isWorkspaceCurrent() || principalRef.current !== actionPrincipal) return;
      
      // Reset form
      setJobName("");
      setJobDescription("");
      setNewJobTasks([]);
      
      fetchJobs();
    } catch (err: unknown) {
      if (!isWorkspaceCurrent() || principalRef.current !== actionPrincipal) return;
      const response = err as { status?: number; details?: { detail?: { code?: string; message?: string } } } | null;
      if (response?.status === 409 && response.details?.detail?.code === "workflow_capability_unavailable") {
        setErrorMsg(response.details.detail.message || "A selected workflow capability is unavailable. Refresh capabilities and try again.");
        await fetchTasks();
        return;
      }
      if (response?.status === 409 && response.details?.detail?.code === "job_review_required") {
        setErrorMsg("A selected task now requires human review. Refresh the task list and run it in Task Management instead.");
        await fetchTasks();
        return;
      }
      if (response?.status === 409 && response.details?.detail?.code === "job_verification_contract_invalid") {
        setErrorMsg("A selected task has an invalid verification contract. Correct it in Task Management before saving the sequence.");
        return;
      }
      setErrorMsg("Failed to create job: " + (err instanceof Error ? err.message : String(err)));
    } finally {
      creating.current.delete(actionPrincipal);
      if (isWorkspaceCurrent()) setCreatingOwners(new Set(creating.current));
    }
  };


  React.useEffect(() => {
    let active = true;
    if (!scope || !isWorkspaceCurrent()) {
      setProviderState({ status: "denied", reason: "Sign in to inspect automation providers." });
      return;
    }
    setProviderState({ status: "loading" });
    void fetchAutomationProviders(scope).then((next) => {
      if (active && isWorkspaceCurrent()) setProviderState(next);
    });
    return () => { active = false; };
  }, [scope, isWorkspaceCurrent]);

  const activeCapabilities = workflowCapabilitiesFor(providerState);
  const taskProviderInfo = activeTaskProvider(providerState);
  const workflowProviderInfo = activeWorkflowProvider(providerState);

  const canEditStudioJob = Boolean(
    studioJob && isWorkspaceCurrent() &&
      providerState.status === "ready" &&
      providerState.data.selection.tenant_id === scope?.tenant_id &&
      workflowProviderInfo?.enabled &&
      workflowProviderInfo.capabilities.supports_edit === true &&
      studioJob.revision &&
      studioJob.status !== "Running" &&
      studioJob.status !== "Abandoned"
  );

  const isStudioEditDirty = Boolean(studioJob &&
    (editName !== studioJob.name ||
      editDescription !== studioJob.description ||
      JSON.stringify(editTasks) !== JSON.stringify(jobTasksToWorkflow(studioJob))));

  function savedActionBlocked(id: string) {
    return studioJob?.id === id && (isStudioEditDirty || !!editConflict || editorBusy);
  }

  function openSavedSchedule(job: Job) {
    if (savedActionBlocked(job.id) || hasCapabilitySteps(job) || !verifiedJobs || !scope || !isWorkspaceCurrent()) return;
    setScheduleTarget({ job, scope });
  }

  const invalidEditSteps = !verifiedTasks || !editTasks.length ||
    workflowIssues(editTasks, visibleTasks, conditionsQualified).some(Boolean);

  const setEditorSnapshot = (job: Job) => {
    const tasks = jobTasksToWorkflow(job);
    setStudioJob(job);
    setEditName(job.name);
    setEditDescription(job.description);
    setEditTasks(tasks);
    setEditConflict(null);
    setErrorMsg("");
  };

  const resetStudioEditor = () => {
    editorGeneration.current += 1;
    setStudioJob(null);
    setEditName("");
    setEditDescription("");
    setEditTasks([]);
    setEditConflict(null);
    setErrorMsg("");
  };

  const canLeaveEditor = () => {
    if (!isWorkspaceCurrent() || editorRequest.current || deleting.current || creating.current.has(principal)) return false;
    return !isStudioEditDirty || window.confirm("Discard unsaved workflow changes?");
  };

  const openJobInStudio = (job: Job) => {
    if (!verifiedJobs || !isWorkspaceCurrent() || editorRequest.current || deleting.current || creating.current.has(principal)) return;
    if (studioJob?.id === job.id) {
      const sameSnapshot =
        sameJobDefinition(studioJob, job) &&
        studioJob.status === job.status &&
        studioJob.last_acceptance_failure === job.last_acceptance_failure &&
        JSON.stringify(studioJob.last_results ?? []) === JSON.stringify(job.last_results ?? []);
      if (sameSnapshot) return;
      if (isStudioEditDirty && !window.confirm("Discard unsaved workflow changes?")) return;
    } else if (!canLeaveEditor()) {
      return;
    }
    editorGeneration.current += 1;
    setEditorSnapshot(job);
  };

  const openNewDraft = () => {
    if (canLeaveEditor()) resetStudioEditor();
  };

  // Session-local draft protection; no duplicate persistent definition.
  const hasNewDraft = Boolean(jobName || jobDescription || newJobTasks.length);
  React.useEffect(() => {
    if (!isStudioEditDirty && !hasNewDraft && !editorActivity) return;
    const warn = (event: BeforeUnloadEvent) => {
      if (!isWorkspaceCurrent()) return;
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [isStudioEditDirty, hasNewDraft, editorActivity, isWorkspaceCurrent]);

  const handleStudioRequest = async (activity: "saving" | "reloading") => {
    if (!studioJob || !scope || !isWorkspaceCurrent() || editorRequest.current || deleting.current) return;
    if (activity === "saving" &&
        (!canEditStudioJob || !studioJob.revision || !isStudioEditDirty || editConflict ||
          invalidEditSteps || !editName.trim() || !editDescription.trim())) return;
    if (activity === "reloading" && isStudioEditDirty &&
        !window.confirm("Discard unsaved workflow changes and load the latest saved version?")) return;

    const jobId = studioJob.id;
    const generation = editorGeneration.current;
    const token = Symbol(activity);
    editorRequest.current = token; // synchronous lock before React commits disabled controls
    const current = () => isWorkspaceCurrent() &&
      editorGeneration.current === generation && editorRequest.current === token;
    setEditorActivity(activity);
    setErrorMsg("");
    try {
      if (!current()) return;
      const endpoint = `/api/automation/jobs/${encodeURIComponent(jobId)}`;
      const updated = activity === "saving"
        ? await apiClient.put<Job>(endpoint, {
            name: editName.trim(),
            description: editDescription.trim(),
            trigger: studioJob.trigger || "Manual Run",
            expected_revision: studioJob.revision,
            tasks: editTasks.map(serializeWorkflowStep),
          }, {}, scope)
        : await apiClient.get<Job>(endpoint, scope);
      if (!current()) return;
      if (!updated || updated.id !== jobId || typeof updated.name !== "string" ||
          typeof updated.description !== "string" || !Array.isArray(updated.tasks) ||
          (activity === "saving" && (typeof updated.revision !== "string" || !updated.revision))) {
        throw new Error("Workflow response did not match the requested definition.");
      }
      setEditorSnapshot(updated);
      void fetchJobs(scope);
    } catch (err) {
      if (!current()) return;
      const status = (err as { status?: number } | null)?.status;
      if (activity === "reloading") {
        setEditConflict({ kind: "reload", message: "Could not reload the latest workflow. Your draft was retained; try reloading again." });
      } else if (status === 409) {
        setEditConflict({ kind: "revision", message: "This workflow was modified elsewhere or is currently running. Reload the latest version before saving." });
      } else if (!status || status >= 500 || status === 403 || status === 404) {
        setEditConflict({ kind: "unverified", message: "The save outcome could not be verified. Your draft was retained. Reload the latest version before saving again." });
      } else {
        setErrorMsg("Workflow changes were rejected. Your draft was retained. " +
          (err instanceof Error ? err.message : String(err)));
      }
    } finally {
      if (current()) {
        editorRequest.current = null;
        setEditorActivity(null);
      }
    }
  };

  // Refresh is an explicit read of the same workspace. Lock the editor during
  // that read so a late list response cannot overwrite newly entered changes.
  const refreshWorkspace = async () => {
    if (!isWorkspaceCurrent() || editorRequest.current || deleting.current ||
        creating.current.has(principal)) return;
    if (!studioJob) {
      await fetchJobs();
      return;
    }
    const generation = editorGeneration.current;
    const token = Symbol("refreshing");
    editorRequest.current = token;
    setEditorActivity("refreshing");
    const current = () => isWorkspaceCurrent() &&
      editorGeneration.current === generation && editorRequest.current === token;
    try {
      const records = await fetchJobs();
      if (!current()) return;
      const latest = records?.find(job => job.id === studioJob.id);
      if (!latest || typeof latest.name !== "string" ||
          typeof latest.description !== "string" || !Array.isArray(latest.tasks)) {
        setEditConflict({
          kind: "unverified",
          message: "The open workflow could not be verified. Your draft was retained. Reload the latest version before saving.",
        });
        return;
      }
      // A prior uncertain write or conflict still requires the existing scoped
      // single-definition reload, rather than being cleared by a list read.
      if (editConflict) return;
      if (!isStudioEditDirty) {
        setEditorSnapshot(latest);
      } else if (sameJobDefinition(studioJob, latest)) {
        // Refresh execution observations without changing the draft baseline.
        setStudioJob(latest);
      } else {
        setEditConflict({
          kind: "revision",
          message: "This workflow changed since it was opened. Your draft was retained. Reload the latest version before saving.",
        });
      }
    } finally {
      if (current()) {
        editorRequest.current = null;
        setEditorActivity(null);
      }
    }
  };

  // AuthService can invalidate the transport witness before AuthProvider has
  // repainted. Never expose retained state on an intervening workspace render.
  if (scope && !isWorkspaceCurrent()) {
    return <AutomationListNotice kind="loading" message="Restoring your session..." />;
  }

  return (
    <>
      <div className="karen-automation karen-automation-workflow space-y-6">
        <AutomationWorkflowHeader
          icon={Workflow}
          section="AUTOMATION STUDIO"
          title="Automation Studio"
          description="Compose, inspect, and monitor provider-governed workflows."
        />

        <div
          aria-label="Automation Studio workspace toolbar"
          className="flex min-h-[56px] flex-wrap items-center justify-between gap-3 rounded-xl border bg-card px-4 py-2 shadow-sm"
        >
          <div className="flex flex-wrap items-center gap-2 text-xs">
            {providerState.status === "ready" ? (
              <>
                <Badge variant="outline">
                  Tasks: {taskProviderInfo?.display_name ?? providerState.data.selection.task_provider_id}
                </Badge>
                <Badge variant="outline">
                  Workflows: {workflowProviderInfo?.display_name ?? providerState.data.selection.workflow_provider_id}
                </Badge>
                <span className="text-muted-foreground">
                  {workflowProviderInfo?.first_party ? "First-party" : "Extension"} · {workflowProviderInfo?.status ?? "active"}
                </span>
              </>
            ) : providerState.status === "denied" ? (
              <span data-testid="automation-provider-status" className="text-muted-foreground">{providerState.reason}</span>
            ) : providerState.status === "unavailable" ? (
              <span data-testid="automation-provider-status" className="text-muted-foreground">{providerState.reason}</span>
            ) : (
              <span data-testid="automation-provider-status" className="text-muted-foreground">Checking automation providers…</span>
            )}
          </div>
          <div className="flex items-center gap-2">
            <Button type="button" variant="outline" size="sm" onClick={() => void refreshWorkspace()}
              disabled={isAuthLoading || !isAuthenticated || isLoading || editorBusy || creatingOwners.has(principal)}>
              Refresh
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setLibraryOpen((open) => !open)}
            >
              {libraryOpen ? "Focus Studio" : `Workflow Library (${jobs.length})`}
            </Button>
            {studioJob && (
              <Button type="button" variant="outline" size="sm" onClick={openNewDraft} disabled={editorBusy}>
                New workflow draft
              </Button>
            )}
          </div>
        </div>
        
        {errorMsg && (
          <Alert variant="destructive">
            <AlertTitle>Job management notice</AlertTitle>
            <AlertDescription>{errorMsg}</AlertDescription>
          </Alert>
        )}

        {studioJob && isWorkspaceCurrent() ? (
          <section aria-label={canEditStudioJob ? "Editable workflow studio" : "Read-only workflow studio"} className="space-y-3">
            <StudioWorkflowToolbar
              mode={canEditStudioJob ? "edit" : "readonly"}
              name={canEditStudioJob ? editName : studioJob.name}
              description={canEditStudioJob ? editDescription : studioJob.description}
              nameInputId="edit-job-name"
              descriptionInputId="edit-job-desc"
              revision={studioJob.revision}
              isDirty={isStudioEditDirty}
              isBusy={editorBusy}
              isRunning={pendingRuns.has(runKey(studioJob.id)) || studioJob.status === "Running"}
              hasConflict={!!editConflict}
              hasInvalidSteps={invalidEditSteps}
              statusNote={
                !canEditStudioJob
                  ? studioJob.status === "Running" || studioJob.status === "Abandoned"
                    ? "Read-only while execution is active or unreconciled."
                    : "Read-only workflow — editing is unavailable for this provider or revision."
                  : undefined
              }
              saveLabel={editorActivity === "saving" ? "Saving changes…" : "Save changes"}
              saveDisabled={editorBusy || !!editConflict || !isStudioEditDirty || !editName.trim() || !editDescription.trim() || invalidEditSteps}
              canRun={
                !editorBusy &&
                !editConflict &&
                !pendingRuns.has(runKey(studioJob.id)) &&
                studioJob.status !== "Running" &&
                studioJob.status !== "Abandoned" &&
                !studioJob.tasks?.some(task => task.review_required || isStepReferenceMissing(task))
              }
              canSchedule={
                !editorBusy &&
                !editConflict &&
                Boolean(verifiedJobs && scope && user?.tenant_id && user.user_id) &&
                !hasCapabilitySteps(studioJob) &&
                !studioJob.tasks?.some(task => task.review_required || isStepReferenceMissing(task))
              }
              canExport={
                !editorBusy &&
                !editConflict &&
                pendingExports.size === 0 &&
                !exportPreview &&
                !hasCapabilitySteps(studioJob) &&
                !studioJob.tasks?.some(task => isStepReferenceMissing(task))
              }
              canImport={Boolean(verifiedTasks)}
              canDelete={
                !editorBusy &&
                !pendingRuns.has(runKey(studioJob.id)) &&
                studioJob.status !== "Running" &&
                studioJob.status !== "Abandoned"
              }
              onNameChange={(value) => { if (isWorkspaceCurrent() && !editorRequest.current && !deleting.current) setEditName(value); }}
              onDescriptionChange={(value) => { if (isWorkspaceCurrent() && !editorRequest.current && !deleting.current) setEditDescription(value); }}
              onSave={() => void handleStudioRequest("saving")}
              onRun={() => void handleExecuteJob(studioJob.id, studioJob.revision)}
              onSchedule={() => openSavedSchedule(studioJob)}
              onExport={() => void handleExportTemplate(studioJob)}
              onImport={() => setImportOpen(true)}
              onNewDraft={openNewDraft}
              onDelete={() => void handleDeleteJob(studioJob.id)}
            />
            {editConflict && (
              <Alert variant="destructive">
                <AlertTitle>{editConflict.kind === "revision" ? "Revision conflict" : "Reload required"}</AlertTitle>
                <AlertDescription className="flex flex-wrap items-center justify-between gap-2">
                  <span>{editConflict.message}</span>
                  <Button type="button" variant="outline" size="sm" disabled={editorBusy} onClick={() => void handleStudioRequest("reloading")}>
                    {editorActivity === "reloading" ? "Reloading latest…" : "Reload latest"}
                  </Button>
                </AlertDescription>
              </Alert>
            )}
            <fieldset disabled={editorBusy} className="min-w-0">
              <JobWorkflowCanvas
                key={studioJob.id}
                tasks={canEditStudioJob ? editTasks : jobTasksToWorkflow(studioJob)}
                library={visibleTasks}
                libraryState={isTasksLoading || isAuthLoading ? "loading" : verifiedTasks ? "ready" : "unavailable"}
                readOnly={!canEditStudioJob}
                capabilities={activeCapabilities}
                conditionsEnabled={conditionsQualified}
                onChange={(next) => { if (canEditStudioJob && isWorkspaceCurrent() && !editorRequest.current && !deleting.current) setEditTasks(next); }}
                onRetry={() => void fetchTasks()}
              />
            </fieldset>
            {!!studioJob.last_results?.length && (
              <div className="rounded-xl border bg-card">
                <div className="flex items-center justify-between px-4 py-2.5">
                  <span className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                    {editConflict ? "Last verified execution" : "Execution drawer"} · {studioJob.last_results.length} step{studioJob.last_results.length === 1 ? "" : "s"}
                  </span>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => setExecutionDrawerOpen((open) => !open)}
                  >
                    {executionDrawerOpen ? "Hide execution" : "Show execution"}
                  </Button>
                </div>
                {executionDrawerOpen && (
                  <div className="max-h-[320px] space-y-2 overflow-y-auto border-t p-4 text-xs" data-testid="studio-execution-drawer">
                    <JobLastRunRecord results={studioJob.last_results} showHeading={false} defaultOpen />
                  </div>
                )}
              </div>
            )}
          </section>
        ) : (
        <section aria-label="New workflow studio" className="space-y-3">
          <StudioWorkflowToolbar
            mode="new"
            name={formOwner === principal ? jobName : ""}
            description={formOwner === principal ? jobDescription : ""}
            nameInputId="job-name"
            descriptionInputId="job-desc"
            isDirty={hasNewDraft}
            isBusy={creatingOwners.has(principal)}
            isRunning={false}
            hasConflict={false}
            hasInvalidSteps={invalidSteps}
            saveLabel={creatingOwners.has(principal) ? "Saving…" : "Save job definition"}
            saveDisabled={!principal || !verifiedTasks || formOwner !== principal || !visibleJobTasks.length || !jobName.trim() || !jobDescription.trim() || invalidSteps || creatingOwners.has(principal)}
            canRun={false}
            canSchedule={false}
            canExport={false}
            canImport={Boolean(verifiedTasks)}
            canDelete={false}
            onNameChange={(value) => { if (isWorkspaceCurrent() && !creating.current.has(principal)) setJobName(value); }}
            onDescriptionChange={(value) => { if (isWorkspaceCurrent() && !creating.current.has(principal)) setJobDescription(value); }}
            onSave={() => void handleCreateJob()}
            onImport={() => setImportOpen(true)}
          />
          <fieldset disabled={creatingOwners.has(principal)} className="min-w-0">
            <JobWorkflowCanvas key={principal} tasks={visibleJobTasks} library={visibleTasks} conditionsEnabled={conditionsQualified}
              capabilities={activeCapabilities}
              libraryState={isTasksLoading || isAuthLoading ? "loading" : verifiedTasks ? "ready" : "unavailable"}
              onRetry={() => void fetchTasks()}
              onChange={next => { if (isWorkspaceCurrent() && !creating.current.has(principal) && principalRef.current === principal && formOwner === principal && verifiedTasks) setNewJobTasks(next); }} />
          </fieldset>
        </section>
        )}

        {libraryOpen && <div className="min-w-0">
          {/* Job List */}
          <div className="min-w-0 space-y-4 xl:col-span-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-lg font-semibold">Active Job Definitions</h3>
              <div className="flex items-center gap-1">
                <Button variant="outline" size="sm" onClick={() => setImportOpen(true)} disabled={!verifiedTasks}>Import template</Button>
              </div>
            </div>
            
            {isAuthLoading ? (
              <AutomationListNotice kind="loading" message="Restoring your session..." />
            ) : !isAuthenticated ? (
              <AutomationListNotice kind="authentication" message="Sign in to view job definitions." />
            ) : isLoading || !verifiedJobs ? (
              <AutomationListNotice kind="loading" message="Loading jobs from backend..." />
            ) : jobsFetchError ? (
              <AutomationListNotice kind="unavailable" message="Job definitions could not be verified with the backend." />
            ) : jobs.length === 0 ? (
              <AutomationListNotice kind="empty" message="No jobs defined yet." />
            ) : verifiedJobs && jobs.map((job: Job, index: number) => (
              <Card className="karen-automation-card" key={job.id || index}>
                <CardHeader>
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <div className="flex items-center gap-2">
                        <CardTitle className="text-base">{job.name}</CardTitle>
                        <Badge variant="outline" className="text-[10px]">{job.id}</Badge>
                      </div>
                      <CardDescription className="text-xs">{job.description}</CardDescription>
                    </div>
                    <div className="flex flex-wrap items-center gap-1">
                        <Button variant="ghost" size="icon" aria-label={`Schedule job ${job.name}`}
                          disabled={savedActionBlocked(job.id) || hasCapabilitySteps(job) || job.tasks?.some(task => task.review_required || isStepReferenceMissing(task)) || !user?.tenant_id || !user.user_id}
                          onClick={() => openSavedSchedule(job)}><CalendarClock className="h-4 w-4" /></Button>
                        <Button variant="ghost" size="icon" aria-label={`Export template ${job.name}`}
                          disabled={savedActionBlocked(job.id) || pendingExports.size > 0 || !!exportPreview || hasCapabilitySteps(job) || job.tasks?.some(task => isStepReferenceMissing(task))}
                          onClick={() => void handleExportTemplate(job)}>
                          <Download className="h-4 w-4" />
                        </Button>
                        <Button variant="ghost" size="sm" aria-label={`Open ${job.name} in Studio`}
                          disabled={editorBusy || creatingOwners.has(principal)} onClick={() => openJobInStudio(job)}>Open in Studio</Button>
                        <Button variant="ghost" size="icon" aria-label={`View workflow ${job.name}`}
                          onClick={() => setPreviewId(job.id)}><Network className="h-4 w-4" /></Button>
                        <Button variant="ghost" size="icon" aria-label={`Run job ${job.name}`}
                          disabled={savedActionBlocked(job.id) || editorBusy || pendingRuns.has(runKey(job.id)) || job.status === "Running" || job.status === "Abandoned" || job.tasks?.some(task => task.review_required || isStepReferenceMissing(task))}
                          onClick={() => handleExecuteJob(job.id, job.revision)}>
                          <Play className="h-4 w-4 text-muted-foreground hover:text-green-500" />
                        </Button>
                        <Button variant="ghost" size="icon" aria-label={`Delete job ${job.name}`}
                          disabled={editorBusy || pendingRuns.has(runKey(job.id)) || job.status === "Running" || job.status === "Abandoned"}
                          onClick={() => handleDeleteJob(job.id)}>
                          <Trash2 className="h-4 w-4 text-muted-foreground hover:text-destructive" />
                        </Button>
                    </div>
                  </div>
                </CardHeader>
                <CardContent>
                  {job.tasks?.some(task => isStepReferenceMissing(task)) && <p role="status" className="text-xs mb-2">This legacy sequence needs its saved task references recovered by an administrator before it can run.</p>}
                  {hasCapabilitySteps(job) && <p role="status" className="text-xs mb-2 text-muted-foreground">Manual run only: capability steps are not yet enabled for scheduled execution or template export.</p>}
                  {job.tasks?.some(task => task.review_required) && <p role="status" className="text-xs mb-2">Human review required. Run review-required tasks in Task Management; this sequence cannot run unattended.</p>}
                  {job.last_acceptance_failure === "JobVerificationFailed" && <p role="status" className="text-xs mb-2">Last run stopped at a failed machine output check; later steps were not executed.</p>}
                  {job.last_acceptance_failure === "JobVerificationContractInvalid" && <p role="status" className="text-xs mb-2">Last run stopped because a saved task has an invalid verification contract.</p>}
                  {job.last_acceptance_failure === "JobReviewRequired" && <p role="status" className="text-xs mb-2">Last run stopped because a saved task required human review.</p>}
                  {pendingRuns.has(runKey(job.id)) && <p role="status" className="text-xs mb-2">Execution request in progress. Waiting for the backend response.</p>}
                  {(job.status === "Running" || job.status === "Abandoned") && (
                    <div className="mb-3 space-y-2">
                      <Button variant="outline" size="sm"
                        onClick={() => void inspectExecution(job.id)}>
                        Inspect execution evidence
                      </Button>
                      {evidence?.jobId === job.id && isCurrentApiPrincipalScope(evidence.scope) && (
                        <div className="rounded-md border p-3 text-sm space-y-2">
                          {evidence.loading && <p role="status">Reading execution evidence…</p>}
                          {evidence.error && <p role="alert">{evidence.error}</p>}
                          {evidence.result && (
                            <>
                              <p className="font-medium">{evidenceStates[evidence.result.state]}</p>
                              <p className="text-xs text-muted-foreground">Snapshot: {new Date(evidence.result.observed_at).toLocaleString()}</p>
                              {evidence.result.coverage === "unavailable" &&
                                <p>No current claim evidence is available.</p>}
                              {evidence.result.steps.map(step => (
                                <p key={step.step_index}>Step {step.step_index + 1}: {stepEvidenceStates[step.state]}
                                  {step.machine_verification?.status === "failed" && " — machine verification failed"}
                                  {step.machine_verification?.status === "passed" && " — output schema passed (external work unverified)"}
                                </p>
                              ))}
                              {evidence.result.state === "expired_unreconciled" &&
                                evidence.result.reconciliation_revision && (
                                  <Button variant="outline" size="sm"
                                    disabled={pendingAbandonments.has(runKey(job.id))}
                                    onClick={() => void abandonInterruption(job.id)}>
                                    Abandon interrupted attempt
                                  </Button>
                                )}
                              <p className="text-xs text-muted-foreground">
                                Recorded runtime observations are not independent verification of effects.
                                Missing evidence does not establish that a step never ran. Automatic restart is blocked.
                              </p>
                            </>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                  {!!job.last_results?.length && (
                    <div className="mt-3">
                      <JobLastRunRecord results={job.last_results} />
                    </div>
                  )}
                  <Label className="text-xs font-semibold">Task & Agent Chain</Label>
                  <div className="relative flex flex-wrap items-start gap-x-2 gap-y-4 mt-3 text-sm">
                    {job.tasks && job.tasks.map((task: JobTask, i: number) => (
                      <React.Fragment key={`${task.capability_id || task.task_id || task.name || "task"}-${i}`}>
                        <div className="flex flex-col items-center text-center gap-1.5">
                          <Badge variant="secondary" className="px-3 py-1 text-xs">
                            {task.name || task.capability_id || task.task_id || "Unavailable task"}
                          </Badge>
                          <div className="flex items-center gap-1 text-xs text-muted-foreground">
                              <Bot className="h-3 w-3" />
                              <span>{task.step_kind === "capability" ? "Governed capability" : (task.primaryAgent || "Unavailable agent")}</span>
                          </div>
                        </div>
                        {job.tasks && i < job.tasks.length - 1 && (
                          <div className="mt-2.5 h-px w-6 bg-border -mx-1" />
                        )}
                      </React.Fragment>
                    ))}
                  </div>
                </CardContent>
                <CardFooter className="text-xs text-muted-foreground pt-4 border-t flex justify-between">
                  <span>Trigger: <strong className="text-foreground">{job.trigger}</strong></span>
                  {job.status && (
                    <Badge variant={job.status === 'Success' ? 'default' : job.status === 'Failed' ? 'destructive' : 'secondary'}>
                      {job.status}
                    </Badge>
                  )}
                </CardFooter>
              </Card>
            ))}
          </div>

        </div>}

        <Alert>
          <Info className="h-4 w-4" />
          <AlertTitle>System Integrity</AlertTitle>
          <AlertDescription>
            Job definitions and recorded outcomes are stored by the backend. Execution uses Karen&apos;s canonical runtime. An interrupted job may require reconciliation; restart does not establish that its steps completed.
            {templateNotice && isCurrentApiPrincipalScope(templateNotice.scope) && (
              <p role="status" className="mt-2">{templateNotice.message}</p>
            )}
            {runNotice && isCurrentApiPrincipalScope(runNotice.scope) && (
                <div className="mt-2 space-y-2">
                  <p role="alert">{runNotice.message}</p>
                  {runNotice.retryKey && verifiedJobs &&
                    jobs.some(job => job.id === runNotice.jobId && !["Running", "Abandoned"].includes(job.status ?? "")) && (
                      <Button variant="outline" size="sm"
                        disabled={savedActionBlocked(runNotice.jobId) || pendingRuns.has(runKey(runNotice.jobId))}
                        onClick={() => {
                          if (isCurrentApiPrincipalScope(runNotice.scope)) {
                            void handleExecuteJob(runNotice.jobId, runNotice.revision, runNotice.retryKey);
                          }
                        }}>
                        Retry same job request
                      </Button>
                    )}
                </div>
            )}
          </AlertDescription>
        </Alert>
      </div>

      {exportPreview && isWorkspaceCurrent() && isCurrentApiPrincipalScope(exportPreview.scope) && (
        <Dialog open onOpenChange={open => { if (!open) closeExportPreview(); }}>
          <DialogContent className="max-h-[90vh] w-[95vw] max-w-2xl overflow-y-auto">
            <DialogHeader>
              <DialogTitle>Review job template export</DialogTitle>
              <DialogDescription>
                Review the exact JSON before downloading. Task names, descriptions and instructions can contain
                private information or secrets. Karen does not certify free text as credential-free.
                Remove sensitive content from the saved workflow before sharing its template.
              </DialogDescription>
            </DialogHeader>
            <pre aria-label="Template contents" tabIndex={0}
              className="max-h-[50vh] overflow-auto whitespace-pre-wrap break-all rounded-md border bg-muted p-3 text-xs">{exportPreview.contents}</pre>
            <label className="flex items-start gap-2 text-sm">
              <input type="checkbox" checked={exportReviewed} onChange={event => {
                reviewedRef.current = event.target.checked;
                setExportReviewed(event.target.checked);
              }} />
              I reviewed the template for sensitive content
            </label>
            <div className="flex flex-wrap justify-end gap-2">
              <Button type="button" variant="outline" onClick={closeExportPreview}>Cancel export</Button>
              <Button type="button" disabled={!exportReviewed} onClick={downloadReviewedTemplate}>Download reviewed template</Button>
            </div>
          </DialogContent>
        </Dialog>
      )}
      {importOpen && verifiedTasks && scope &&
        <JobTemplateImportDialog scope={scope} tasks={visibleTasks} onClose={() => setImportOpen(false)} onImported={handleImported} />}
      {scheduleTarget && verifiedJobs && isCurrentApiPrincipalScope(scheduleTarget.scope) &&
        <JobScheduleDialog job={scheduleTarget.job} scope={scheduleTarget.scope} onClose={() => setScheduleTarget(null)} />}
      <Dialog open={verifiedJobs && !!previewId} onOpenChange={open => !open && setPreviewId(null)}>
        <DialogContent className="max-h-[90vh] w-[95vw] max-w-[95vw] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{verifiedJobs ? jobs.find(job => job.id === previewId)?.name || "Job workflow" : "Job workflow"}</DialogTitle>
            <DialogDescription>
              Saved sequence, opened read-only. Select a step to inspect its recorded configuration, including
              input bindings. Open the workflow in Studio to make changes when editing is available.
            </DialogDescription>
          </DialogHeader>
          {verifiedJobs && previewId && (() => {
            const job = jobs.find(item => item.id === previewId);
            if (!job) return null;
            return <JobWorkflowCanvas key={job.id} readOnly startLabel={job.trigger || "Start"}
              tasks={jobTasksToWorkflow(job)}
              capabilities={activeCapabilities}
              library={visibleTasks} libraryState={verifiedTasks ? "ready" : "unavailable"} onChange={() => {}} onRetry={() => {}} />;
          })()}
        </DialogContent>
      </Dialog>
    </>
  );
}
