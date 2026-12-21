
"use client";

import React, { useCallback } from "react";
import useAuth from "@/lib/useAuth";
import { captureApiPrincipalScope, isCurrentApiPrincipalScope, type ApiPrincipalScope } from "@/lib/api";
import { AutomationListNotice } from "@/components/automation/AutomationListNotice";
import { AutomationWorkflowHeader } from "@/components/automation/AutomationWorkflowHeader";
import { Card, CardContent, CardDescription, CardHeader, CardTitle, CardFooter } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Workflow, PlusCircle, Trash2, Info, Play, GripVertical, FilePlus2, Bot, Settings, ScrollText } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";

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
  created_at?: string;
  last_acceptance_failure?: "JobReviewRequired" | "JobVerificationFailed" | "JobVerificationContractInvalid" | null;
}

interface JobTask {
  task_id?: string | null;
  name?: string | null;
  primaryAgent?: string | null;
  instructions?: string | null;
  review_required?: boolean | null;
}

interface Task {
  id: string;
  name: string;
  description?: string;
  instructions?: string;
  primaryAgent?: string;
  acceptanceCriteria?: string;
}
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
  DialogFooter,
  DialogClose,
} from "@/components/ui/dialog";

type SequenceTask = {
  name: string;
  instructions?: string;
  id: string;
  primaryAgent?: string;
};

/**
 * @file SequencesPage.tsx
 * @description Page for creating and managing multi-step Jobs (formerly Sequences) via /api/automation/jobs.
 */
export default function SequencesPage() {
  const { isAuthenticated, isLoading: isAuthLoading, user } = useAuth();
  const principal = isAuthenticated && user?.tenant_id && user.user_id
    ? JSON.stringify([user.tenant_id, user.user_id]) : "";
  const principalRef = React.useRef(principal);
  principalRef.current = principal;
  const executionRequests = React.useRef(new Set<string>());
  const [pendingRuns, setPendingRuns] = React.useState<ReadonlySet<string>>(new Set());
  const [runNotice, setRunNotice] = React.useState<{ scope: ApiPrincipalScope; jobId: string; message: string; retryKey?: string } | null>(null);
  const runKey = (id: string) => JSON.stringify([principal, id]);
  const abandoning = React.useRef(new Set<string>());
  const [pendingAbandonments, setPendingAbandonments] = React.useState<ReadonlySet<string>>(new Set());
  const evidenceRevision = React.useRef(0);
  const [evidence, setEvidence] = React.useState<{
    scope: ApiPrincipalScope; jobId: string; loading: boolean;
    result?: JobEvidence; error?: string;
  } | null>(null);
  const jobsRevision = React.useRef(0);
  const tasksRevision = React.useRef(0);
  const [jobsOwner, setJobsOwner] = React.useState<string | null>(null);
  const [formOwner, setFormOwner] = React.useState(principal);
  const [tasksOwner, setTasksOwner] = React.useState<string | null>(null);
  const [jobs, setJobs] = React.useState<Job[]>([]);
  const [availableTasks, setAvailableTasks] = React.useState<Task[]>([]);
  const [isLoading, setIsLoading] = React.useState(true);
  const [jobsFetchError, setJobsFetchError] = React.useState(false);
  const [isTasksLoading, setIsTasksLoading] = React.useState(true);
  const [errorMsg, setErrorMsg] = React.useState("");

  // State for the creation form
  const [jobName, setJobName] = React.useState("");
  const [jobDescription, setJobDescription] = React.useState("");
  const [jobTrigger, setJobTrigger] = React.useState("Manual Run");

  const fetchJobs = useCallback(async (scope?: ApiPrincipalScope) => {
    const owner = principal;
    const current = () => principalRef.current === owner && (!scope || isCurrentApiPrincipalScope(scope));
    if (!current()) return;
    const revision = ++jobsRevision.current;
    if (!owner) {
      setJobs([]); setJobsOwner(null); setJobsFetchError(false);
      setErrorMsg("Sign in to manage jobs."); setIsLoading(false);
      return;
    }
    setIsLoading(true); setJobsOwner(null); setJobsFetchError(false); setErrorMsg("");
    try {
      const { apiClient } = await import("@/lib/api");
      if (!current() || jobsRevision.current !== revision) return;
      const data = await apiClient.get<Job[]>("/api/automation/jobs/", scope);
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
  }, [principal]);

  const fetchTasks = useCallback(async () => {
    const owner = principal;
    if (principalRef.current !== owner) return;
    const revision = ++tasksRevision.current;
    if (!owner) {
      setAvailableTasks([]); setTasksOwner(null); setIsTasksLoading(false);
      return;
    }
    setIsTasksLoading(true); setTasksOwner(null);
    try {
      const { apiClient } = await import("@/lib/api");
      if (principalRef.current !== owner || tasksRevision.current !== revision) return;
      const data = await apiClient.get<Task[]>("/api/tasks/");
      if (principalRef.current !== owner || tasksRevision.current !== revision) return;
      if (!Array.isArray(data)) throw new Error("Invalid task list from backend.");
      setAvailableTasks(data); setTasksOwner(owner);
    } catch (error) {
      if (principalRef.current !== owner || tasksRevision.current !== revision) return;
      setAvailableTasks([]); setTasksOwner(null);
      console.error("Failed to fetch tasks for sequences", error);
    } finally {
      if (principalRef.current === owner && tasksRevision.current === revision) setIsTasksLoading(false);
    }
  }, [principal]);

  React.useEffect(() => {
    if (isAuthLoading) return;
    void fetchJobs(); void fetchTasks();
    return () => { jobsRevision.current += 1; tasksRevision.current += 1; };
  }, [isAuthLoading, fetchJobs, fetchTasks]);

  React.useEffect(() => {
    setFormOwner(principal);
    setNewJobTasks([]); setJobName(""); setJobDescription(""); setJobTrigger("Manual Run");
    setEditingConfig(null); setTempInstructions("");
  }, [principal]);

  const verifiedJobs = !!principal && jobsOwner === principal;
  const verifiedTasks = !!principal && tasksOwner === principal;
  const visibleTasks = verifiedTasks ? availableTasks : [];

  // State for the task list
  const [newJobTasks, setNewJobTasks] = React.useState<SequenceTask[]>([]);
  const visibleJobTasks = formOwner === principal ? newJobTasks : [];

  // State for the instruction editing dialog
  const [editingConfig, setEditingConfig] = React.useState<{ taskName: string; instructions: string; onSave: (newInstructions: string) => void; } | null>(null);
  const [tempInstructions, setTempInstructions] = React.useState("");

  const handleAddTaskToJob = (task: Task) => {
    if (!verifiedTasks || formOwner !== principal || task.acceptanceCriteria?.trim()) return;
    setNewJobTasks([...newJobTasks, {
      name: task.name,
      instructions: task.instructions || '',
      id: task.id,
      primaryAgent: task.primaryAgent,
    }]);
  };

  const handleRemoveTaskFromJob = (index: number) => {
    const updated = [...newJobTasks];
    updated.splice(index, 1);
    setNewJobTasks(updated);
  };
  
  const openInstructionEditor = (taskName: string, instructions: string, onSave: (newInstructions: string) => void) => {
    setTempInstructions(instructions);
    setEditingConfig({ taskName, instructions, onSave });
  };
  
  const handleSaveInstructions = () => {
    if (editingConfig) {
      editingConfig.onSave(tempInstructions);
      setEditingConfig(null);
    }
  };

  const inspectExecution = async (id: string) => {
    if (!verifiedJobs || !user?.tenant_id || !user.user_id) return;
    const scope = captureApiPrincipalScope(user.tenant_id, user.user_id);
    if (!scope || !isCurrentApiPrincipalScope(scope)) return;
    const revision = ++evidenceRevision.current;
    const current = () => evidenceRevision.current === revision && isCurrentApiPrincipalScope(scope);
    setEvidence({ scope, jobId: id, loading: true });
    try {
      const { apiClient } = await import("@/lib/api");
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
    if (!verifiedJobs || evidence?.jobId !== id || !isCurrentApiPrincipalScope(evidence.scope) ||
        evidence.result?.state !== "expired_unreconciled" ||
        !evidence.result.reconciliation_revision) return;
    const { scope, result } = evidence;
    const key = runKey(id);
    if (abandoning.current.has(key)) return;
    if (!confirm("Abandon this interrupted attempt? Prior external effects may already have occurred. This permanently blocks execution of this job definition and does not undo any effects.")) return;
    abandoning.current.add(key);
    setPendingAbandonments(new Set(abandoning.current));
    const revision = ++evidenceRevision.current;
    const current = () => isCurrentApiPrincipalScope(scope) && evidenceRevision.current === revision;
    setEvidence({ scope, jobId: id, loading: true });
    try {
      const { apiClient } = await import("@/lib/api");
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
      setPendingAbandonments(new Set(abandoning.current));
    }
  };

  const handleDeleteJob = async (id: string) => {
    if (!principal || !verifiedJobs) {
      setErrorMsg("Sign in to manage jobs.");
      return;
    }
    if (!confirm("Are you sure you want to delete this job?")) return;
    const actionPrincipal = principal;
    try {
      const { apiClient } = await import('@/lib/api');
      if (principalRef.current !== actionPrincipal) return;
      await apiClient.delete(`/api/automation/jobs/${id}`);
      if (principalRef.current !== actionPrincipal) return;
      void fetchJobs();
    } catch (err: unknown) {
      if (principalRef.current !== actionPrincipal) return;
      alert("Failed to delete job: " + (err instanceof Error ? err.message : String(err)));
    }
  };

  const handleExecuteJob = async (id: string, retryKey?: string) => {
    if (!principal || !verifiedJobs) {
      setErrorMsg("Sign in to manage jobs.");
      return;
    }
    const job = jobs.find(item => item.id === id);
    if (!user?.tenant_id || !user.user_id || !job || ["Running", "Abandoned"].includes(job.status ?? "") ||
        job.tasks?.some(task => task.review_required || !task.task_id)) return;
    const actionPrincipal = principal;
    const scope = captureApiPrincipalScope(user.tenant_id, user.user_id);
    if (!scope || !isCurrentApiPrincipalScope(scope)) return;
    const current = () => principalRef.current === actionPrincipal && isCurrentApiPrincipalScope(scope);
    const key = runKey(id);
    if (executionRequests.current.has(key)) return;
    executionRequests.current.add(key);
    setPendingRuns(new Set(executionRequests.current));
    setRunNotice(null);
    let idempotencyKey = retryKey;
    try {
      idempotencyKey ??= globalThis.crypto.randomUUID();
      const { apiClient } = await import('@/lib/api');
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
          ? "The original job request is already consumed. No additional execution was started."
          : acceptanceMessage ?? (idempotencyKey
            ? "Job execution outcome is unverified. Check the saved job status or retry the same request."
            : "A secure execution request identity could not be created. No execution request was sent.") });
      await fetchJobs(scope);
    } finally {
      executionRequests.current.delete(key);
      setPendingRuns(new Set(executionRequests.current));
    }
  };

  const handleCreateJob = async () => {
    if (!principal || !verifiedTasks || formOwner !== principal) {
      setErrorMsg("Sign in to manage jobs.");
      return;
    }
    if (!jobName.trim()) {
      alert("Please provide a name for the job.");
      return;
    }
    if (visibleJobTasks.length === 0) {
      alert("Please add at least one task to the job.");
      return;
    }

    const actionPrincipal = principal;
    try {
      const { apiClient } = await import('@/lib/api');
      if (principalRef.current !== actionPrincipal) return;
      await apiClient.post('/api/automation/jobs/', {
        name: jobName,
        description: jobDescription,
        tasks: visibleJobTasks.map(t => ({
          task_id: t.id,
          instructions: t.instructions,
        })),
        trigger: jobTrigger
      });
      if (principalRef.current !== actionPrincipal) return;
      
      // Reset form
      setJobName("");
      setJobDescription("");
      setNewJobTasks([]);
      
      fetchJobs();
    } catch (err: unknown) {
      if (principalRef.current !== actionPrincipal) return;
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
      alert("Failed to create job: " + (err instanceof Error ? err.message : String(err)));
    }
  };


  return (
    <>
      <div className="karen-automation karen-automation-workflow space-y-6">
        <AutomationWorkflowHeader
          icon={Workflow}
          section="SEQUENCE WORKFLOWS"
          title="Jobs"
          description="Orchestrate multiple tasks into a single persistent workflow."
        />
        
        {errorMsg && (
          <Alert variant="destructive">
            <AlertTitle>Error Loading Jobs</AlertTitle>
            <AlertDescription>{errorMsg}</AlertDescription>
          </Alert>
        )}

        <div className="grid min-w-0 grid-cols-1 gap-6 xl:grid-cols-3">
          {/* Job List */}
          <div className="min-w-0 space-y-4 xl:col-span-2">
            <div className="flex items-center justify-between">
              <h3 className="text-lg font-semibold">Active Job Definitions</h3>
              <Button variant="outline" size="sm" onClick={() => void fetchJobs()} disabled={isAuthLoading || !isAuthenticated}>Refresh</Button>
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
                        <Button variant="ghost" size="icon" aria-label={`Run job ${job.name}`}
                          disabled={pendingRuns.has(runKey(job.id)) || job.status === "Running" || job.status === "Abandoned" || job.tasks?.some(task => task.review_required || !task.task_id)}
                          onClick={() => handleExecuteJob(job.id)}>
                          <Play className="h-4 w-4 text-muted-foreground hover:text-green-500" />
                        </Button>
                        <Button variant="ghost" size="icon" aria-label={`Delete job ${job.name}`}
                          disabled={pendingRuns.has(runKey(job.id)) || job.status === "Running" || job.status === "Abandoned"}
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

          {/* Create New Job Form */}
          <div className="min-w-0 xl:col-span-1">
            <Card className="karen-automation-card xl:sticky xl:top-20">
              <CardHeader>
                <CardTitle className="flex items-center"><FilePlus2 className="mr-2 h-5 w-5"/>Define New Job</CardTitle>
                <CardDescription>Chain existing tasks into a sequence.</CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="space-y-1.5">
                    <Label htmlFor="job-name">Job Name</Label>
                    <Input 
                      id="job-name" 
                      placeholder="e.g., Daily Content Pipeline" 
                      value={formOwner === principal ? jobName : ""}
                      onChange={(e) => setJobName(e.target.value)}
                    />
                </div>
                <div className="space-y-1.5">
                    <Label htmlFor="job-desc">Description</Label>
                    <Textarea 
                      id="job-desc" 
                      placeholder="Describe the goal of this job." 
                      rows={2} 
                      value={formOwner === principal ? jobDescription : ""}
                      onChange={(e) => setJobDescription(e.target.value)}
                    />
                </div>
                <div className="space-y-1.5">
                    <Label htmlFor="job-trigger">Trigger Type</Label>
                    <Input 
                      id="job-trigger" 
                      placeholder="Manual Run, Cron, Event..." 
                      value={formOwner === principal ? jobTrigger : "Manual Run"}
                      onChange={(e) => setJobTrigger(e.target.value)}
                    />
                </div>
                <div className="space-y-1.5">
                  <Label>Workflow Chain (Steps)</Label>
                  <div className="p-3 border rounded-md h-64 overflow-y-auto space-y-2 bg-muted/30">
                      {visibleJobTasks.length === 0 ? (
                          <p className="text-xs text-center text-muted-foreground py-2">No tasks in job. Click &quot;Add Task Step&quot; to begin.</p>
                      ) : (
                          visibleJobTasks.map((task, index) => (
                          <div key={`${task.name}-${index}`} className="flex items-center space-x-2 p-2 rounded-md bg-background border">
                              <GripVertical className="h-4 w-4 text-muted-foreground" />
                              <span className="text-sm flex-1 truncate">{task.name}</span>
                              <Button variant="ghost" size="icon" className="h-7 w-7" onClick={() => openInstructionEditor(task.name, task.instructions || '', (newInstructions) => {
                                const updatedTasks = [...newJobTasks];
                                updatedTasks[index].instructions = newInstructions;
                                setNewJobTasks(updatedTasks);
                              })}>
                                <Settings className="h-4 w-4 text-muted-foreground hover:text-primary"/>
                              </Button>
                              <Button variant="ghost" size="icon" className="h-7 w-7" onClick={() => handleRemoveTaskFromJob(index)}>
                                <Trash2 className="h-3 w-3 text-muted-foreground hover:text-destructive"/>
                              </Button>
                          </div>
                          ))
                      )}
                  </div>
                  <Dialog>
                    <DialogTrigger asChild>
                        <Button variant="outline" className="w-full mt-2" disabled={isTasksLoading || !verifiedTasks || visibleTasks.length === 0}>
                            <PlusCircle className="mr-2 h-4 w-4" />
                            {isTasksLoading ? "Loading Tasks..." : "Add Task Step"}
                        </Button>
                    </DialogTrigger>
                    <DialogContent>
                        <DialogHeader>
                            <DialogTitle>Add Step to Sequence</DialogTitle>
                            <DialogDescription>
                                Select a live task to add to the chain.
                            </DialogDescription>
                        </DialogHeader>
                        <div className="py-2 max-h-[50vh] overflow-y-auto">
                            <div className="flex flex-col space-y-2">
                                {visibleTasks.map(task => (
                                <div key={task.id} className="flex items-center justify-between p-3 rounded-md border bg-muted/40">
                                    <div className="flex-1 pr-4">
                                        <div className="flex items-center space-x-3">
                                            <ScrollText className="h-4 w-4 text-muted-foreground" />
                                            <p className="text-sm font-medium">{task.name}</p>
                                        </div>
                                        <p className="text-xs text-muted-foreground mt-1 pl-7 truncate">{task.description}</p>
                                        {task.acceptanceCriteria?.trim() && <p className="text-xs text-muted-foreground mt-1 pl-7">Requires human review; run in Task Management.</p>}
                                    </div>
                                    <Button 
                                    size="sm"
                                    disabled={!!task.acceptanceCriteria?.trim()}
                                    onClick={() => handleAddTaskToJob(task)}
                                    variant="secondary"
                                    >
                                    <PlusCircle className="mr-2 h-4 w-4" />
                                    Add
                                    </Button>
                                </div>
                                ))}
                            </div>
                        </div>
                         <DialogFooter>
                            <DialogClose asChild>
                                <Button type="button">Done</Button>
                            </DialogClose>
                        </DialogFooter>
                    </DialogContent>
                  </Dialog>
                </div>
              </CardContent>
              <CardFooter>
                <Button className="w-full" onClick={handleCreateJob} disabled={!principal || !verifiedTasks || formOwner !== principal || visibleJobTasks.length === 0}>
                  <PlusCircle className="mr-2 h-4 w-4" />
                  Save Job Definition
                </Button>
              </CardFooter>
            </Card>
          </div>
        </div>

        <Alert>
          <Info className="h-4 w-4" />
          <AlertTitle>System Integrity</AlertTitle>
          <AlertDescription>
            Job definitions and recorded outcomes are stored by the backend. Execution uses Karen&apos;s canonical runtime. An interrupted job may require reconciliation; restart does not establish that its steps completed.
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

      {/* Instruction Editor Dialog */}
      <Dialog open={formOwner === principal && !!editingConfig} onOpenChange={(isOpen) => !isOpen && setEditingConfig(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Configure Step: <span className="text-primary">{editingConfig?.taskName}</span></DialogTitle>
            <DialogDescription>
               Provide specific instructions or parameters for this task, just for this step in the job. This will override the task&apos;s default instructions.
            </DialogDescription>
          </DialogHeader>
          <div className="py-4">
            <Textarea
              value={tempInstructions}
              onChange={(e) => setTempInstructions(e.target.value)}
              placeholder="e.g., {'topic': 'AI in 2024', 'tone': 'formal'} or 'Summarize the attached document.'"
              rows={10}
              className="font-mono text-xs"
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setEditingConfig(null)}>Cancel</Button>
            <Button onClick={handleSaveInstructions}>Save Step Instructions</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
