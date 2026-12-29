
"use client";

import { Card, CardContent, CardDescription, CardHeader, CardTitle, CardFooter } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

import { Clock, PlusCircle, Trash2, AlertTriangle, Info, CheckCircle2, Eye, SlidersHorizontal, FileCheck2 } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue, SelectGroup, SelectLabel, SelectSeparator } from "@/components/ui/select";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import { useState, useEffect, useCallback, useRef } from "react";
import useAuth from "@/lib/useAuth";
import { AutomationListNotice } from "@/components/automation/AutomationListNotice";
import { AutomationWorkflowHeader } from "@/components/automation/AutomationWorkflowHeader";
import { ApiError, apiClient } from "@/lib/api";

export interface CronOutcome {
  status: string;
  reason_code: string;
  summary: string;
  correlation_id?: string | null;
  target_status?: string | null;
  recorded_at?: string | null;
}

export interface CronBlocker {
  code: string;
  title: string;
  summary: string;
  recommended_action: string;
  correlation_id?: string | null;
}

export interface CronTargetAction {
  cronId: string;
  type: string;
  targetId: string;
  taskName?: string;
}

interface CronJob {
  id: string;
  name?: string;
  schedule: string;
  timezone_id?: string;
  local_time?: string | null;
  targetId?: string;
  target_id?: string;
  type: string;
  action?: string;
  enabled: boolean;
  created_at: string;
  updated_at?: string;
  taskName?: string;
  nextRun?: string;
  last_scheduled_occurrence_at?: string | null;
  last_run_at?: string | null;
  last_successful_delivery_at?: string | null;
  last_error?: string | null;
  last_outcome?: CronOutcome | null;
  current_blocker?: CronBlocker | null;
}

interface Task {
  id: string;
  name: string;
  status?: string;
  executionId?: string | null;
  reviewedAt?: string | null;
  [key: string]: unknown;
}

interface Sequence {
  id: string;
  name: string;
  status?: string;
  [key: string]: unknown;
}

function formatTimestamp(value?: string | null, fallback = "Not recorded"): string {
  if (!value) return fallback;
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return parsed.toLocaleString();
}

function formatNextOccurrence(nextRun?: string, enabled?: boolean): string {
  if (enabled === false || nextRun === "Disabled") return "Paused";
  if (!nextRun) return "Not scheduled";
  const parsed = new Date(nextRun);
  if (Number.isNaN(parsed.getTime())) return nextRun;
  return parsed.toLocaleString();
}

function resolveBlocker(job: CronJob, targetTask?: Task): CronBlocker | null {
  const backendBlocker = job.current_blocker ?? null;
  if (
    backendBlocker &&
    (backendBlocker.code === "blocked_awaiting_review" ||
      backendBlocker.code === "deliverable_awaiting_review") &&
    targetTask &&
    targetTask.status &&
    targetTask.status !== "ReviewRequired"
  ) {
    return null;
  }
  if (backendBlocker) {
    return backendBlocker;
  }
  if (targetTask?.status === "ReviewRequired") {
    return {
      code: "deliverable_awaiting_review",
      title: "Awaiting your review",
      summary: "The previous deliverable is ready for review before the next scheduled occurrence.",
      recommended_action: "review_deliverable",
      correlation_id: null,
    };
  }
  if (job.last_error) {
    const lower = job.last_error.toLowerCase();
    if (lower.startsWith("blocked: awaiting review") || lower.startsWith("blocked_awaiting_review")) {
      return {
        code: "blocked_awaiting_review",
        title: "Awaiting your review",
        summary: "The previous deliverable is ready for review. The scheduled occurrence was skipped.",
        recommended_action: "review_deliverable",
        correlation_id: null,
      };
    }
    if (
      job.last_error !== "scheduled_target_failed" &&
      job.last_error !== "scheduled_target_rejected"
    ) {
      return {
        code: "scheduled_dispatch_failed",
        title: "Dispatch error",
        summary: "The scheduled occurrence could not be dispatched due to an internal error.",
        recommended_action: "inspect_execution",
        correlation_id: null,
      };
    }
  }
  return null;
}

/**
 * @file CronJobsPage.tsx
 * @description Preview page for scheduling Tasks using cron expressions.
 */
async function sleep(ms: number): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, ms));
}

async function loadCronJobsWithRetry(isCurrent: () => boolean): Promise<CronJob[]> {
  const retryDelaysMs = [250, 750];
  let lastError: unknown;

  for (let attempt = 0; attempt <= retryDelaysMs.length; attempt += 1) {
    if (!isCurrent()) throw new Error("Schedule request superseded by a new principal or revision");
    try {
      // Do not share an in-flight authenticated response across components,
      // principals, or sessions.
      return await apiClient.get<CronJob[]>("/api/automation/cron");
    } catch (error) {
      lastError = error;

      if (error instanceof ApiError && (error.status === 404 || error.status === 429) && attempt < retryDelaysMs.length) {
        await sleep(retryDelaysMs[attempt]);
        if (!isCurrent()) throw new Error("Schedule request superseded before retry");
        continue;
      }

      throw error;
    }
  }

  throw lastError instanceof Error ? lastError : new Error("Failed to load cron jobs");
}

export default function CronJobsPage({
  refreshVersion = 0,
  onReviewTarget,
  onInspectExecution,
}: {
  refreshVersion?: number;
  onReviewTarget?: (target: CronTargetAction) => void;
  onInspectExecution?: (target: CronTargetAction) => void;
} = {}) {

  const [jobs, setJobs] = useState<CronJob[]>([]);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [sequences, setSequences] = useState<Sequence[]>([]);
  const [loading, setLoading] = useState(true);
  const [fetchError, setFetchError] = useState(false);
  const [expandedManageId, setExpandedManageId] = useState<string | null>(null);
  const { isAuthenticated, isLoading: isAuthLoading, user } = useAuth();
  const principal = isAuthenticated && user?.tenant_id && user.user_id
    ? JSON.stringify([user.tenant_id, user.user_id])
    : "";
  // Synchronous render-time principal check prevents an old account response
  // committing between identity change and the next effect cleanup.
  const currentPrincipal = useRef(principal);
  currentPrincipal.current = principal;
  const jobsRevision = useRef(0);
  const dependenciesRevision = useRef(0);
  const [jobsOwner, setJobsOwner] = useState<string | null>(null);
  const [dependenciesOwner, setDependenciesOwner] = useState<string | null>(null);
  
  // Form State
  const [taskName, setTaskName] = useState("");
  const [schedule, setSchedule] = useState("");
  const [targetId, setTargetId] = useState("");
  const [type, setType] = useState("Sequence"); // "Sequence" or "Task"
  const [enabled, setEnabled] = useState(true);

  const fetchDependencies = useCallback(async () => {
    const requestPrincipal = principal;
    if (currentPrincipal.current !== requestPrincipal) return;
    const revision = ++dependenciesRevision.current;
    if (!requestPrincipal) {
      setTasks([]);
      setSequences([]);
      setDependenciesOwner(null);
      return;
    }

    setDependenciesOwner(null);
    try {
      const [tasksRes, seqsRes] = await Promise.all([
        apiClient.get<Task[]>("/api/tasks"),
        apiClient.get<Sequence[]>("/api/automation/jobs"),
      ]);
      if (currentPrincipal.current !== requestPrincipal ||
          dependenciesRevision.current !== revision) return;
      setTasks(tasksRes || []);
      setSequences(seqsRes || []);
      setDependenciesOwner(requestPrincipal);
    } catch (error) {
      if (currentPrincipal.current !== requestPrincipal ||
          dependenciesRevision.current !== revision) return;
      setTasks([]);
      setSequences([]);
      setDependenciesOwner(null);
      console.error("Failed to fetch schedule dependencies", error);
    }
  }, [principal]);

  const fetchJobs = useCallback(async () => {
    const requestPrincipal = principal;
    if (currentPrincipal.current !== requestPrincipal) return;
    const revision = ++jobsRevision.current;
    if (!requestPrincipal) {
      setFetchError(false);
      setJobs([]);
      setJobsOwner(null);
      setLoading(false);
      return;
    }

    setLoading(true);
    setFetchError(false);
    setJobsOwner(null);
    try {
      const res = await loadCronJobsWithRetry(() =>
        currentPrincipal.current === requestPrincipal &&
        jobsRevision.current === revision,
      );
      if (currentPrincipal.current !== requestPrincipal ||
          jobsRevision.current !== revision) return;
      setJobs(res);
      setJobsOwner(requestPrincipal);
    } catch (error) {
      if (currentPrincipal.current !== requestPrincipal ||
          jobsRevision.current !== revision) return;
      setJobs([]);
      setFetchError(true);
      setJobsOwner(requestPrincipal);
      if (!(error instanceof ApiError &&
            (error.status === 401 || error.status === 404 || error.status === 429))) {
        console.error("Failed to fetch cron jobs", error);
      }
    } finally {
      if (currentPrincipal.current === requestPrincipal &&
          jobsRevision.current === revision) {
        setLoading(false);
      }
    }
  }, [principal]);

  useEffect(() => {
    if (isAuthLoading) return;

    void fetchJobs();
    void fetchDependencies();
    return () => {
      // Invalidate any requests still pending when the principal changes
      // or the workspace unmounts.
      jobsRevision.current += 1;
      dependenciesRevision.current += 1;
    };
  }, [fetchJobs, fetchDependencies, isAuthLoading, refreshVersion]);

  useEffect(() => {
    // Form selections belong to the active principal and cannot be reused
    // after switching accounts or tenants.
    setTargetId("");
    setTaskName("");
    setSchedule("");
    setType("Sequence");
    setExpandedManageId(null);
  }, [principal]);

  const verifiedJobs = jobsOwner === principal && !!principal;
  const verifiedDependencies = dependenciesOwner === principal && !!principal;
  const visibleTasks = verifiedDependencies ? tasks : [];
  const visibleSequences = verifiedDependencies ? sequences : [];

  const handleCreateJob = async () => {
    if (!principal || !verifiedDependencies) return;
    if (!taskName || !schedule || !targetId) return;
    const actionPrincipal = principal;

    try {
      await apiClient.post("/api/automation/cron", {
        taskName,
        schedule,
        type,
        targetId,
        enabled,
      });
      if (currentPrincipal.current !== actionPrincipal) return;
      setTaskName("");
      setSchedule("");
      setTargetId("");
      fetchJobs();
    } catch (error) {
      console.error("Failed to create cron job", error);
      alert("Failed to create cron Job. Ensure schedule is valid.");
    }
  };

  const handleToggle = async (id: string, currentEnabled: boolean) => {
    if (!principal || !verifiedJobs) return;
    const actionPrincipal = principal;
    try {
      await apiClient.put(`/api/automation/cron/${id}/toggle`, { enabled: !currentEnabled });
      if (currentPrincipal.current !== actionPrincipal) return;
      fetchJobs();
    } catch (error) {
      console.error("Failed to toggle cron job", error);
    }
  };

  const handleDelete = async (id: string) => {
    if (!principal || !verifiedJobs) return;
    const actionPrincipal = principal;
    try {
      await apiClient.delete(`/api/automation/cron/${id}`);
      if (currentPrincipal.current !== actionPrincipal) return;
      setExpandedManageId((current) => (current === id ? null : current));
      fetchJobs();
    } catch (error) {
      console.error("Failed to delete cron job", error);
    }
  };

  return (
    <div className="karen-automation karen-automation-workflow space-y-6">
      <AutomationWorkflowHeader
          icon={Clock}
          section="SCHEDULE CONTROL"
          title="Cron Job Assignments"
          description="Manage live scheduled automations executing on the backend."
        />
      
      <Alert>
        <Clock className="h-4 w-4" />
        <AlertTitle>Scheduler Controls</AlertTitle>
        <AlertDescription>
          Manage saved schedules through the authenticated backend. A visible schedule does not independently verify scheduler health or execution.
        </AlertDescription>
      </Alert>

      {!isAuthLoading && !isAuthenticated && (
        <Alert variant="destructive">
          <AlertTriangle className="h-4 w-4" />
          <AlertTitle>Authentication Required</AlertTitle>
          <AlertDescription>
            Sign in to manage cron jobs. Your session must be active to sync with the backend scheduler.
          </AlertDescription>
        </Alert>
      )}

      <div className="grid min-w-0 grid-cols-1 gap-6 xl:grid-cols-3">
        {/* Cron Job List */}
        <div className="min-w-0 space-y-4 xl:col-span-2">
          <h3 className="text-lg font-semibold">Scheduled Jobs {loading && <span className="text-sm font-normal text-muted-foreground ml-2">(Syncing...)</span>}</h3>
          {isAuthLoading ? (
            <AutomationListNotice kind="loading" message="Restoring your session..." />
          ) : !isAuthenticated ? (
            <AutomationListNotice kind="authentication" message="Sign in to view scheduled jobs." />
          ) : loading || !verifiedJobs ? (
            <AutomationListNotice kind="loading" message="Loading scheduled jobs from backend..." />
          ) : fetchError ? (
            <AutomationListNotice kind="unavailable" message="Schedules unavailable: the backend could not verify saved schedules." />
          ) : jobs.length === 0 ? (
            <AutomationListNotice kind="empty" message="No cron jobs configured yet." />
          ) : null}
          {!isAuthLoading && isAuthenticated && !loading && !fetchError && verifiedJobs && jobs.map((job, index) => {
            const resolvedTargetId = job.targetId || job.target_id || "";
            const targetTask = job.type === "Task" && resolvedTargetId
              ? visibleTasks.find((t) => t.id === resolvedTargetId)
              : undefined;
            const activeBlocker = resolveBlocker(job, targetTask);
            const isAwaitingReview = activeBlocker?.recommended_action === "review_deliverable";
            const deliveryTimestamp =
              job.last_successful_delivery_at ||
              (targetTask?.status === "Success" ? targetTask.reviewedAt : null) ||
              null;
            const displayName = job.taskName || job.name || "Unnamed Task";
            const targetAction: CronTargetAction | null = resolvedTargetId
              ? { cronId: job.id, type: job.type, targetId: resolvedTargetId, taskName: displayName }
              : null;
            const manageOpen = expandedManageId === job.id;

            return (
            <Card className="karen-automation-card" key={job.id || index}>
              <CardHeader className="pb-3">
                 <div className="flex flex-wrap items-start justify-between gap-3">
                   <div className="min-w-0 flex-1 space-y-1">
                     <CardTitle className="text-base flex flex-wrap items-center gap-2">
                         <Badge variant="outline" className="text-sm font-mono">{job.schedule}</Badge>
                         <span>{displayName}</span>
                         <Badge variant={job.type === 'Sequence' ? "default" : "secondary"} className="text-xs">{job.type}</Badge>
                         {!job.enabled && <Badge variant="outline" className="text-xs">Paused</Badge>}
                     </CardTitle>
                     <dl className="grid grid-cols-1 gap-x-6 gap-y-1 pt-1 text-xs text-muted-foreground sm:grid-cols-2">
                       <div>
                         <dt className="inline font-medium text-foreground">Next occurrence: </dt>
                         <dd className="inline">{formatNextOccurrence(job.nextRun, job.enabled)}</dd>
                       </div>
                       <div>
                         <dt className="inline font-medium text-foreground">Last scheduled occurrence: </dt>
                         <dd className="inline">{formatTimestamp(job.last_scheduled_occurrence_at, "Not evaluated yet")}</dd>
                       </div>
                       <div>
                         <dt className="inline font-medium text-foreground">Last actual execution: </dt>
                         <dd className="inline">{formatTimestamp(job.last_run_at, "Not executed yet")}</dd>
                       </div>
                       <div>
                         <dt className="inline font-medium text-foreground">Last successful delivery: </dt>
                         <dd className="inline">{formatTimestamp(deliveryTimestamp, "None yet")}</dd>
                       </div>
                     </dl>
                   </div>
                  <div className="flex flex-wrap items-center gap-1">
                      <Switch 
                        checked={job.enabled} 
                        onCheckedChange={() => handleToggle(job.id, job.enabled)}
                        aria-label={`Toggle ${job.taskName || job.name} schedule`}
                      />
                      <Button
                        variant="ghost"
                        size="icon"
                        aria-label={`Delete ${displayName} schedule`}
                        onClick={() => handleDelete(job.id)}
                      >
                        <Trash2 className="h-4 w-4 text-muted-foreground hover:text-destructive" />
                      </Button>
                  </div>
                </div>
              </CardHeader>
              <CardContent className="space-y-3 pt-0 text-xs">
                {activeBlocker ? (
                  <div
                    role="status"
                    className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 space-y-1.5"
                  >
                    <p className="font-semibold text-amber-800 dark:text-amber-300">
                      Current blocker: {activeBlocker.title}
                    </p>
                    <p className="text-foreground break-words">
                      {activeBlocker.summary}
                    </p>
                    {activeBlocker.correlation_id && activeBlocker.recommended_action !== "review_deliverable" && (
                      <p className="font-mono text-[11px] text-muted-foreground">
                        Reference: {activeBlocker.correlation_id}
                      </p>
                    )}
                  </div>
                ) : job.last_outcome ? (
                  <p role="status" className="flex items-center gap-1.5 text-muted-foreground">
                    {job.last_outcome.status === "delivered" && (
                      <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" />
                    )}
                    <span>Last outcome: {job.last_outcome.summary}</span>
                  </p>
                ) : null}

                <div className="flex flex-wrap items-center gap-2">
                  {isAwaitingReview && onReviewTarget && targetAction && (
                    <Button
                      type="button"
                      size="sm"
                      variant="default"
                      onClick={() => onReviewTarget(targetAction)}
                    >
                      <FileCheck2 className="mr-1.5 h-3.5 w-3.5" />
                      Review deliverable
                    </Button>
                  )}
                  {onInspectExecution && targetAction && (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => onInspectExecution(targetAction)}
                    >
                      <Eye className="mr-1.5 h-3.5 w-3.5" />
                      View execution
                    </Button>
                  )}
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    aria-expanded={manageOpen}
                    onClick={() => setExpandedManageId(manageOpen ? null : job.id)}
                  >
                    <SlidersHorizontal className="mr-1.5 h-3.5 w-3.5" />
                    Manage schedule
                  </Button>
                </div>

                {manageOpen && (
                  <div className="rounded-lg border bg-muted/30 p-3 space-y-2 text-muted-foreground">
                    <div className="flex flex-wrap gap-x-4 gap-y-1">
                      <span>Timezone: <strong className="text-foreground">{job.timezone_id || "UTC"}</strong></span>
                      {job.local_time && (
                        <span>Local time: <strong className="text-foreground">{job.local_time}</strong></span>
                      )}
                      <span>Action: <strong className="text-foreground">{job.action || "execute"}</strong></span>
                      {resolvedTargetId && (
                        <span className="font-mono">Target: {resolvedTargetId}</span>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        onClick={() => handleToggle(job.id, job.enabled)}
                      >
                        {job.enabled ? "Pause schedule" : "Resume schedule"}
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant="destructive"
                        onClick={() => handleDelete(job.id)}
                      >
                        Delete schedule
                      </Button>
                    </div>
                  </div>
                )}
              </CardContent>
            </Card>
            );
          })}
        </div>

        {/* Create New Cron Job Form */}
        <div className="min-w-0 xl:col-span-1">
           <Card className="karen-automation-card xl:sticky xl:top-20">
            <CardHeader>
              <CardTitle>Schedule a New Job</CardTitle>
              <CardDescription>Assign a task or sequence to a schedule.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
               <div className="space-y-1.5">
                  <Label htmlFor="cron-task">Task or Sequence to Schedule</Label>
                   <Select value={targetId} onValueChange={(val) => {
                     const selectedSeq = visibleSequences.find(t => t.id === val);
                     const selectedTask = visibleTasks.find(t => t.id === val);
                     if (selectedSeq) {
                       setTargetId(val);
                       setTaskName(selectedSeq.name || selectedSeq.id);
                       setType("Sequence");
                     } else if (selectedTask) {
                       setTargetId(val);
                       setTaskName(selectedTask.name || selectedTask.id);
                       setType("Task");
                     }
                   }}>
                    <SelectTrigger id="cron-task">
                      <SelectValue placeholder="Select a task or sequence" />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectGroup>
                        <SelectLabel>Sequences</SelectLabel>
                        {visibleSequences.map(t => (
                           <SelectItem key={t.id} value={t.id}>{t.name || t.id}</SelectItem>
                        ))}
                      </SelectGroup>
                      <SelectSeparator />
                      <SelectGroup>
                        <SelectLabel>Tasks</SelectLabel>
                        {visibleTasks.map(t => (
                           <SelectItem key={t.id} value={t.id}>{t.name || t.id}</SelectItem>
                        ))}
                      </SelectGroup>
                    </SelectContent>
                  </Select>
               </div>
               <div className="space-y-1.5">
                  <Label htmlFor="cron-schedule">Cron Schedule</Label>
                  <Input 
                    id="cron-schedule" 
                    placeholder="e.g., 0 9 * * 1-5" 
                    value={schedule}
                    onChange={(e) => setSchedule(e.target.value)}
                  />
                   <p className="text-xs text-muted-foreground">
                     Standard cron syntax. E.g., &quot;*/5 * * * *&quot; for every 5 minutes.
                   </p>
               </div>
               <div className="flex items-center space-x-2 pt-2">
                  <Switch 
                    id="cron-enabled" 
                    checked={enabled}
                    onCheckedChange={(c) => setEnabled(c as boolean)}
                  />
                  <Label htmlFor="cron-enabled">Enable this job upon creation</Label>
               </div>
            </CardContent>
            <CardFooter>
              <Button onClick={handleCreateJob} className="w-full" disabled={!principal || !verifiedDependencies || !targetId || !schedule}>
                <PlusCircle className="mr-2 h-4 w-4" />
                Schedule Job
              </Button>
            </CardFooter>
          </Card>
        </div>
      </div>
      
      <Alert>
        <Info className="h-4 w-4" />
        <AlertTitle>Developer Insight</AlertTitle>
        <AlertDescription>
         The backend scheduler evaluates due runs natively using `croniter`. Creating a job dynamically enqueues it to the live polling system without restarts. Execution and persistence guarantees must be verified through backend receipts.
        </AlertDescription>
      </Alert>
    </div>
  );
}
