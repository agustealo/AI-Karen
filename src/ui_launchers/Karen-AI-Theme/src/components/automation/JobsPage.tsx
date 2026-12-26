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
import { JobTemplateImportDialog } from "@/components/automation/JobTemplateImportDialog";
import { JobWorkflowCanvas, workflowIssues, type WorkflowTask, type JobCondition, type JobStepInput, type LibraryTask } from "@/components/automation/JobWorkflowCanvas";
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

/** Mirrors the backend JobBindingReceiptResponse contract (pinned by test_binding_contract_parity.py). */
type JobBindingReceipt = {
  name: string;
  source_step: number;
  field: string;
  path?: string;
  type: string;
  sha256: string;
  bytes: number;
  required: boolean;
};

/** Recorded outcome of one step of the most recent run, as persisted by JobService. */
type JobStepResult = {
  step?: string | null;
  task_definition_id?: string | null;
  success?: boolean | null;
  accepted?: boolean | null;
  runtime_task_id?: string | null;
  status?: string | null;
  response?: string | null;
  degraded?: boolean | null;
  degradation_reason?: string | null;
  actual_provider?: string | null;
  actual_model?: string | null;
  source_count?: number | null;
  citation_count?: number | null;
  sources?: Array<{ title?: string | null; url?: string | null }> | null;
  machine_verification?: {
    status: "not_configured" | "passed" | "failed";
    independently_verified: false;
    reason?: string | null;
  } | null;
  input_bindings?: JobBindingReceipt[] | null;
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
  task_id?: string | null;
  name?: string | null;
  primaryAgent?: string | null;
  instructions?: string | null;
  review_required?: boolean | null;
  when?: JobCondition | null;
  else_task_id?: string | null;
  inputs?: JobStepInput[] | null;
}

function jobTasksToWorkflow(job: Job): WorkflowTask[] {
  return (job.tasks || []).map((task, index) => ({
    id: task.task_id || `unavailable-${index}`,
    name: task.name || "Unavailable task",
    instructions: task.instructions || "",
    primaryAgent: task.primaryAgent || undefined,
    when: task.when,
    else_task_id: task.else_task_id,
    inputs: task.inputs && task.inputs.length ? task.inputs : undefined,
  }));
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
  const [runNotice, setRunNotice] = React.useState<{ scope: ApiPrincipalScope; jobId: string; message: string; retryKey?: string } | null>(null);
  const runKey = (id: string) => JSON.stringify([principal, id]);
  const abandoning = React.useRef(new Set<string>());
  const [pendingAbandonments, setPendingAbandonments] = React.useState<ReadonlySet<string>>(new Set());
  const exporting = React.useRef(new Set<string>());
  const [pendingExports, setPendingExports] = React.useState<ReadonlySet<string>>(new Set());
  const [templateNotice, setTemplateNotice] = React.useState<{ scope: ApiPrincipalScope; message: string } | null>(null);
  const [importOpen, setImportOpen] = React.useState(false);
  const [providerState, setProviderState] = React.useState<AutomationProviderState>({ status: "loading" });
  const [studioJob, setStudioJob] = React.useState<Job | null>(null);
  const [libraryOpen, setLibraryOpen] = React.useState(true);
  const [executionDrawerOpen, setExecutionDrawerOpen] = React.useState(false);
  const [editName, setEditName] = React.useState("");
  const [editDescription, setEditDescription] = React.useState("");
  const [editTasks, setEditTasks] = React.useState<WorkflowTask[]>([]);
  const [editorActivity, setEditorActivity] = React.useState<"saving" | "reloading" | null>(null);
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
      const data = await apiClient.get<Task[]>("/api/tasks/", scope);
      if (!isWorkspaceCurrent() || principalRef.current !== owner || tasksRevision.current !== revision) return;
      if (!Array.isArray(data)) throw new Error("Invalid task list from backend.");
      setAvailableTasks(data); setTasksOwner(owner);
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

  const handleExecuteJob = async (id: string, retryKey?: string) => {
    if (!principal || !verifiedJobs) {
      setErrorMsg("Sign in to manage jobs.");
      return;
    }
    if (!scope || !isWorkspaceCurrent() || editorRequest.current || deleting.current) return;
    const job = jobs.find(item => item.id === id);
    if (!user?.tenant_id || !user.user_id || !job || ["Running", "Abandoned"].includes(job.status ?? "") ||
        job.tasks?.some(task => task.review_required || !task.task_id)) return;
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
        { idempotency_key: idempotencyKey }, {}, scope);
      if (!current()) return;
      await fetchJobs(scope);
    } catch (error: unknown) {
      if (!current()) return;
      const response = error as { status?: number; details?: { detail?: { code?: string } } } | null;
      const consumed = response?.status === 409 &&
        response.details?.detail?.code === "execution_request_consumed";
      const acceptanceCode = response?.status === 409 ? response.details?.detail?.code : undefined;
      const acceptanceMessage = acceptanceCode === "job_reference_recovery_required"
        ? "Sequence not started: its saved task references must be recovered."
        : acceptanceCode === "job_review_required"
        ? "Sequence stopped: a saved task requires human review. Run that task in Task Management. Earlier steps may already have executed."
        : acceptanceCode === "job_verification_failed"
          ? "Sequence stopped: required machine verification failed. Later steps were not executed."
          : acceptanceCode === "job_verification_contract_invalid"
            ? "Sequence stopped: a saved task's verification contract is invalid. Correct its definition before running again."
            : undefined;
      setRunNotice({ scope, jobId: id,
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
    if (!verifiedJobs || !scope || !isWorkspaceCurrent()) return;
    const key = runKey(job.id);
    if (exporting.current.has(key)) return;
    exporting.current.add(key);
    setPendingExports(new Set(exporting.current));
    setTemplateNotice(null);
    try {
      const template = await apiClient.get<Record<string, unknown>>(
        `/api/automation/jobs/${encodeURIComponent(job.id)}/template`, scope,
      );
      if (!isWorkspaceCurrent() || !isCurrentApiPrincipalScope(scope)) return;
      if (!template || template.kind !== "karen.job-template" || template.apiVersion !== 1 ||
          !Array.isArray(template.steps) || template.steps.length === 0) {
        setTemplateNotice({ scope, message: `The template for ${job.name} could not be verified. Nothing was downloaded.` });
        return;
      }
      const blob = new Blob([JSON.stringify(template, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      try {
        const link = window.document.createElement("a");
        const slug = (typeof template.name === "string" && template.name ? template.name : job.name)
          .toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || "job";
        link.href = url;
        link.download = `${slug}.job-template.json`;
        window.document.body.appendChild(link);
        link.click();
        link.remove();
      } finally {
        URL.revokeObjectURL(url);
      }
    } catch {
      if (isWorkspaceCurrent() && isCurrentApiPrincipalScope(scope)) {
        setTemplateNotice({ scope, message: `The template for ${job.name} could not be exported. Nothing was downloaded.` });
      }
    } finally {
      exporting.current.delete(key);
      if (isWorkspaceCurrent()) setPendingExports(new Set(exporting.current));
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
        tasks: visibleJobTasks.map(t => ({
          task_id: t.id,
          instructions: t.instructions,
          ...(t.when ? { when: t.when, else_task_id: t.else_task_id } : {}),
          ...(t.inputs && t.inputs.length ? { inputs: t.inputs } : {}),
        })),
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
      const response = err as { status?: number; details?: { detail?: { code?: string } } } | null;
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
        studioJob.status === job.status &&
        studioJob.revision === job.revision &&
        studioJob.name === job.name &&
        studioJob.description === job.description &&
        JSON.stringify(studioJob.tasks ?? []) === JSON.stringify(job.tasks ?? []);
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
            tasks: editTasks.map((task) => ({
              task_id: task.id,
              instructions: task.instructions,
              ...(task.inputs?.length ? { inputs: task.inputs } : {}),
              ...(task.when ? { when: task.when, else_task_id: task.else_task_id } : {}),
            })),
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
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-muted/40 px-4 py-2.5 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold">{studioJob.name}</span>
                {isStudioEditDirty && <Badge variant="secondary">Unsaved changes</Badge>}
                {!canEditStudioJob && (
                  <span className="text-xs text-muted-foreground">
                    {studioJob.status === "Running" || studioJob.status === "Abandoned"
                      ? "Read-only while execution is active or unreconciled."
                      : "Read-only workflow — editing is unavailable for this provider or revision."}
                  </span>
                )}
              </div>
              <Badge variant="outline">{canEditStudioJob ? `Revision ${studioJob.revision}` : "Read-only"}</Badge>
            </div>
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
            {canEditStudioJob && (
              <div className="grid gap-4 rounded-xl border bg-card p-4 md:grid-cols-2">
                <div className="space-y-1.5">
                  <Label htmlFor="edit-job-name">Job name</Label>
                  <Input id="edit-job-name" value={editName} disabled={editorBusy} onChange={(e) => { if (isWorkspaceCurrent() && !editorRequest.current && !deleting.current) setEditName(e.target.value); }} />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="edit-job-desc">Description</Label>
                  <Textarea id="edit-job-desc" rows={2} value={editDescription} disabled={editorBusy} onChange={(e) => { if (isWorkspaceCurrent() && !editorRequest.current && !deleting.current) setEditDescription(e.target.value); }} />
                </div>
              </div>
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
            {canEditStudioJob && (
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs text-muted-foreground">
                  Saving updates this workflow in place without altering existing schedules.
                </span>
                <Button
                  type="button"
                  onClick={() => void handleStudioRequest("saving")}
                  disabled={editorBusy || !!editConflict || !isStudioEditDirty || !editName.trim() || !editDescription.trim() || invalidEditSteps}
                >
                  {editorActivity === "saving" ? "Saving changes…" : "Save changes"}
                </Button>
              </div>
            )}
            {!!studioJob.last_results?.length && (
              <div className="rounded-xl border bg-card">
                <div className="flex items-center justify-between px-4 py-2.5">
                  <span className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                    Execution drawer · {studioJob.last_results.length} step{studioJob.last_results.length === 1 ? "" : "s"}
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
                  <div className="h-[240px] space-y-2 overflow-y-auto border-t p-4 text-xs" data-testid="studio-execution-drawer">
                    {studioJob.last_results.map((step, idx) => (
                      <div key={idx} className="rounded-lg border bg-muted/30 p-2.5">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-medium">Step {idx + 1}: {step.step || `Step ${idx + 1}`}</span>
                          <Badge variant="outline">
                            {step.accepted ? "Accepted deliverable" : step.success ? "Completed (unaccepted)" : "Unsuccessful"}
                          </Badge>
                        </div>
                        {step.response && (
                          <p className="mt-1 whitespace-pre-wrap text-muted-foreground">{step.response}</p>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </section>
        ) : (
        <section aria-label="New workflow studio" className="space-y-4">
          <div className="grid gap-4 rounded-xl border bg-card p-4 md:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="job-name">Job name</Label>
              <Input id="job-name" placeholder="e.g. Daily content pipeline" value={formOwner === principal ? jobName : ""} disabled={creatingOwners.has(principal)} onChange={e => { if (isWorkspaceCurrent() && !creating.current.has(principal)) setJobName(e.target.value); }} />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="job-desc">Description</Label>
              <Textarea id="job-desc" rows={2} placeholder="Describe the goal of this job." value={formOwner === principal ? jobDescription : ""} disabled={creatingOwners.has(principal)} onChange={e => { if (isWorkspaceCurrent() && !creating.current.has(principal)) setJobDescription(e.target.value); }} />
            </div>
          </div>
          <fieldset disabled={creatingOwners.has(principal)} className="min-w-0 space-y-4">
            <JobWorkflowCanvas key={principal} tasks={visibleJobTasks} library={visibleTasks} conditionsEnabled={conditionsQualified}
              capabilities={activeCapabilities}
              libraryState={isTasksLoading || isAuthLoading ? "loading" : verifiedTasks ? "ready" : "unavailable"}
              onRetry={() => void fetchTasks()}
              onChange={next => { if (isWorkspaceCurrent() && !creating.current.has(principal) && principalRef.current === principal && formOwner === principal && verifiedTasks) setNewJobTasks(next); }} />
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-muted-foreground">Saving creates a manual workflow; it does not schedule or run it.</span>
              <Button onClick={() => void handleCreateJob()} disabled={!principal || !verifiedTasks || formOwner !== principal || !visibleJobTasks.length || !jobName.trim() || !jobDescription.trim() || invalidSteps || creatingOwners.has(principal)}>
                <PlusCircle className="mr-2 h-4 w-4" /> {creatingOwners.has(principal) ? "Saving…" : "Save job definition"}
              </Button>
            </div>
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
                <Button variant="outline" size="sm" onClick={() => void fetchJobs()} disabled={isAuthLoading || !isAuthenticated}>Refresh</Button>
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
                          disabled={job.tasks?.some(task => task.review_required || !task.task_id) || !user?.tenant_id || !user.user_id}
                          onClick={() => {
                            if (!verifiedJobs || !scope || !isWorkspaceCurrent()) return;
                            setScheduleTarget({ job, scope });
                          }}><CalendarClock className="h-4 w-4" /></Button>
                        <Button variant="ghost" size="icon" aria-label={`Export template ${job.name}`}
                          disabled={pendingExports.has(runKey(job.id)) || job.tasks?.some(task => !task.task_id)}
                          onClick={() => void handleExportTemplate(job)}>
                          <Download className="h-4 w-4" />
                        </Button>
                        <Button variant="ghost" size="sm" aria-label={`Open ${job.name} in Studio`}
                          disabled={editorBusy || creatingOwners.has(principal)} onClick={() => openJobInStudio(job)}>Open in Studio</Button>
                        <Button variant="ghost" size="icon" aria-label={`View workflow ${job.name}`}
                          onClick={() => setPreviewId(job.id)}><Network className="h-4 w-4" /></Button>
                        <Button variant="ghost" size="icon" aria-label={`Run job ${job.name}`}
                          disabled={editorBusy || pendingRuns.has(runKey(job.id)) || job.status === "Running" || job.status === "Abandoned" || job.tasks?.some(task => task.review_required || !task.task_id)}
                          onClick={() => handleExecuteJob(job.id)}>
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
                  {job.tasks?.some(task => !task.task_id) && <p role="status" className="text-xs mb-2">This legacy sequence needs its saved task references recovered by an administrator before it can run.</p>}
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
                    <div className="mt-3 space-y-2">
                      <Label className="text-xs font-semibold">Last run record</Label>
                      <p className="text-xs text-muted-foreground">
                        Runtime completion, schema verification and deliverable acceptance are separate outcomes.
                        A completed runtime step is not an accepted deliverable, and a passed schema check does not
                        verify external work.
                      </p>
                      {job.last_results.map((result, i) => (
                        <details key={i} className="rounded-md border p-2 text-xs">
                          <summary className="cursor-pointer break-words font-medium">
                            Step {i + 1}: {result.step || "task"} — {result.accepted === true
                              ? "accepted"
                              : result.success
                                ? "completed, not accepted"
                                : "unsuccessful"}
                            {result.degraded && ` · degraded fallback (${result.degradation_reason || "reason not recorded"})`}
                            {result.machine_verification?.status === "failed" && " · machine verification failed"}
                            {result.machine_verification?.status === "passed" && " · output schema passed (external work unverified)"}
                          </summary>
                          <div className="mt-2 space-y-1 break-words">
                            {result.status && <p>Runtime status · {result.status}</p>}
                            {result.actual_provider || result.actual_model
                              ? <p>Provider · {result.actual_provider || "not recorded"} · Model · {result.actual_model || "not recorded"}</p>
                              : <p className="text-muted-foreground">Provider and model identities were not recorded for this step.</p>}
                            {result.response
                              ? <div className="space-y-1">
                                <p className="font-medium">Answer returned</p>
                                <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded bg-muted/30 p-2 text-xs">{result.response}</pre>
                              </div>
                              : <p>No natural-language answer was returned for this step.</p>}
                            {!!result.sources?.length && <div className="space-y-1">
                              <p className="font-medium">Sources ({result.source_count ?? result.sources.length} recorded)</p>
                              <ul className="space-y-1">
                                {result.sources.map((source, index) => <li key={index} className="break-all">
                                  {source.title || "Untitled source"}{source.url ? ` — ${source.url}` : ""}
                                </li>)}
                              </ul>
                              {(result.source_count ?? result.sources.length) > result.sources.length &&
                                <p className="text-muted-foreground">Showing the first {result.sources.length} of {result.source_count} recorded source references.</p>}
                            </div>}
                            {!!result.citation_count && <p>Citations recorded · {result.citation_count}</p>}
                            {!!result.input_bindings?.length && <>
                              <p className="font-medium">Input binding receipts</p>
                              <ul className="space-y-1">
                                {result.input_bindings.map(receipt => <li key={receipt.name} className="break-words">
                                  {receipt.name} ({receipt.type}{receipt.required ? "" : ", optional"}) ← step {receipt.source_step + 1} · {receipt.path ? `${receipt.field}.${receipt.path}` : receipt.field} · {receipt.bytes} bytes · sha256 {receipt.sha256.slice(0, 12)}…
                                </li>)}
                              </ul>
                            </>}
                            {result.machine_verification?.reason && <p className="text-muted-foreground">Verification · {result.machine_verification.reason}</p>}
                          </div>
                        </details>
                      ))}
                    </div>
                  )}
                  <Label className="text-xs font-semibold">Task & Agent Chain</Label>
                  <div className="relative flex flex-wrap items-start gap-x-2 gap-y-4 mt-3 text-sm">
                    {job.tasks && job.tasks.map((task: JobTask, i: number) => (
                      <React.Fragment key={`${task.task_id || task.name || "task"}-${i}`}>
                        <div className="flex flex-col items-center text-center gap-1.5">
                          <Badge variant="secondary" className="px-3 py-1 text-xs">
                            {task.name || task.task_id || "Unavailable task"}
                          </Badge>
                          <div className="flex items-center gap-1 text-xs text-muted-foreground">
                              <Bot className="h-3 w-3" />
                              <span>{task.primaryAgent || "Unavailable agent"}</span>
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
                        disabled={pendingRuns.has(runKey(runNotice.jobId))}
                        onClick={() => {
                          if (isCurrentApiPrincipalScope(runNotice.scope)) {
                            void handleExecuteJob(runNotice.jobId, runNotice.retryKey);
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
