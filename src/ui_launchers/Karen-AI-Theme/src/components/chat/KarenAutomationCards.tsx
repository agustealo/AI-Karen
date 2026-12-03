"use client";

export interface AutomationProposal {
  proposalId: string;
  title: string;
  objective: string;
  scheduleLabel: string;
  schedule: string;
  timezoneId: string;
  localTime: string;
  agent: string;
  requiredCapabilities: string[];
  webSearchRequired: boolean;
  webSearchAvailable: boolean;
  status: "awaiting_confirmation";
  confirmed: false;
  persisted: false;
}

export interface AutomationReceipt {
  taskId: string;
  cronId: string;
  taskName: string;
  schedule: string;
  nextRun: string;
  timestampUtc: string;
  timezoneId: string;
  localTime: string;
  localDatetime: string;
  agent: string;
  status: "scheduled";
  replayed: boolean;
  webSearchAvailable?: boolean;
}

const AGENT_ID_RE = /^[A-Za-z0-9_.-]{1,96}$/;
const SAFE_ID_RE = /^[A-Za-z0-9_.:-]{1,128}$/;

const PROPOSAL_FIELDS = new Set([
  "proposal_id",
  "title",
  "objective",
  "schedule_label",
  "schedule",
  "timezone_id",
  "local_time",
  "agent",
  "required_capabilities",
  "web_search_required",
  "web_search_available",
  "status",
  "confirmed",
  "persisted",
]);

const RECEIPT_REQUIRED_FIELDS = [
  "task_id",
  "cron_id",
  "task_name",
  "schedule",
  "next_run",
  "timestamp_utc",
  "timezone_id",
  "local_time",
  "local_datetime",
  "agent",
  "status",
  "replayed",
] as const;

const RECEIPT_ALLOWED_FIELDS = new Set<string>([
  ...RECEIPT_REQUIRED_FIELDS,
  "web_search_available",
]);

function readBoundedString(value: unknown, maxLen: number): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > maxLen) return null;
  for (let i = 0; i < trimmed.length; i += 1) {
    if (trimmed.charCodeAt(i) < 32) return null;
  }
  return trimmed;
}

/**
 * Parse only the canonical runtime's staged unpersisted automation proposal.
 * Staged proposals confirm intent preparation only; never persistence or authority.
 */
export function parseAutomationProposal(data: unknown): AutomationProposal | null {
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    return null;
  }
  const record = data as Record<string, unknown>;
  const keys = Object.keys(record);
  if (
    keys.length !== PROPOSAL_FIELDS.size ||
    keys.some((key) => !PROPOSAL_FIELDS.has(key))
  ) {
    return null;
  }

  const proposalId = readBoundedString(record.proposal_id, 128);
  const title = readBoundedString(record.title, 160);
  const objective = readBoundedString(record.objective, 500);
  const scheduleLabel = readBoundedString(record.schedule_label, 120);
  const schedule = readBoundedString(record.schedule, 64);
  const timezoneId = readBoundedString(record.timezone_id, 128);
  const localTime = readBoundedString(record.local_time, 32);
  const agent = readBoundedString(record.agent, 96);

  if (
    !proposalId ||
    !SAFE_ID_RE.test(proposalId) ||
    !title ||
    !objective ||
    !scheduleLabel ||
    !schedule ||
    !timezoneId ||
    !localTime ||
    !agent ||
    !AGENT_ID_RE.test(agent) ||
    !Array.isArray(record.required_capabilities) ||
    record.required_capabilities.length < 1 ||
    record.required_capabilities.length > 8 ||
    typeof record.web_search_required !== "boolean" ||
    typeof record.web_search_available !== "boolean" ||
    record.status !== "awaiting_confirmation" ||
    record.confirmed !== false ||
    record.persisted !== false
  ) {
    return null;
  }

  const requiredCapabilities: string[] = [];
  for (const item of record.required_capabilities) {
    const clean = readBoundedString(item, 80);
    if (!clean) return null;
    requiredCapabilities.push(clean);
  }

  return {
    proposalId,
    title,
    objective,
    scheduleLabel,
    schedule,
    timezoneId,
    localTime,
    agent,
    requiredCapabilities,
    webSearchRequired: record.web_search_required,
    webSearchAvailable: record.web_search_available,
    status: "awaiting_confirmation",
    confirmed: false,
    persisted: false,
  };
}

/**
 * Parse only a verified persisted automation schedule receipt emitted after
 * atomic PostgreSQL storage commit.
 */
export function parseAutomationReceipt(data: unknown): AutomationReceipt | null {
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    return null;
  }
  const record = data as Record<string, unknown>;
  const keys = Object.keys(record);
  if (
    RECEIPT_REQUIRED_FIELDS.some((field) => !Object.hasOwn(record, field)) ||
    keys.some((key) => !RECEIPT_ALLOWED_FIELDS.has(key))
  ) {
    return null;
  }

  const taskId = readBoundedString(record.task_id, 128);
  const cronId = readBoundedString(record.cron_id, 128);
  const taskName = readBoundedString(record.task_name, 160);
  const schedule = readBoundedString(record.schedule, 64);
  const nextRun = readBoundedString(record.next_run, 128);
  const timestampUtc = readBoundedString(record.timestamp_utc, 128);
  const timezoneId = readBoundedString(record.timezone_id, 128);
  const localTime = readBoundedString(record.local_time, 32);
  const localDatetime = readBoundedString(record.local_datetime, 128);
  const agent = readBoundedString(record.agent, 96);

  if (
    !taskId ||
    !SAFE_ID_RE.test(taskId) ||
    !cronId ||
    !SAFE_ID_RE.test(cronId) ||
    !taskName ||
    !schedule ||
    !nextRun ||
    !timestampUtc ||
    !timezoneId ||
    !localTime ||
    !localDatetime ||
    !agent ||
    !AGENT_ID_RE.test(agent) ||
    record.status !== "scheduled" ||
    typeof record.replayed !== "boolean"
  ) {
    return null;
  }

  if (
    Object.hasOwn(record, "web_search_available") &&
    typeof record.web_search_available !== "boolean"
  ) {
    return null;
  }

  return {
    taskId,
    cronId,
    taskName,
    schedule,
    nextRun,
    timestampUtc,
    timezoneId,
    localTime,
    localDatetime,
    agent,
    status: "scheduled",
    replayed: record.replayed,
    ...(typeof record.web_search_available === "boolean"
      ? { webSearchAvailable: record.web_search_available }
      : {}),
  };
}

export function KarenAutomationProposalCard({
  data,
}: {
  data: unknown;
}) {
  const proposal = parseAutomationProposal(data);
  if (!proposal) return null;

  return (
    <section
      data-testid="karen-automation-proposal-card"
      aria-label="Governed recurring task proposal"
      className="my-3 rounded-xl border border-amber-500/40 bg-amber-500/5 p-3 text-sm"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <p className="font-semibold text-foreground">{proposal.title}</p>
          <p className="text-xs text-muted-foreground">{proposal.objective}</p>
        </div>
        <span className="inline-flex items-center rounded-full border border-amber-500/50 bg-amber-500/10 px-2.5 py-0.5 text-xs font-medium text-amber-700 dark:text-amber-300">
          Awaiting confirmation
        </span>
      </div>

      <dl className="mt-2.5 grid gap-1.5 text-xs text-muted-foreground sm:grid-cols-2">
        <div>
          <dt className="font-medium text-foreground">Proposed schedule</dt>
          <dd>{proposal.scheduleLabel} (`{proposal.schedule}`)</dd>
        </div>
        <div>
          <dt className="font-medium text-foreground">Registered agent</dt>
          <dd className="font-mono">{proposal.agent}</dd>
        </div>
        <div>
          <dt className="font-medium text-foreground">Timezone</dt>
          <dd>{proposal.timezoneId}</dd>
        </div>
        <div>
          <dt className="font-medium text-foreground">Required capabilities</dt>
          <dd className="font-mono">{proposal.requiredCapabilities.join(", ")}</dd>
        </div>
      </dl>

      {proposal.webSearchRequired && !proposal.webSearchAvailable && (
        <p className="mt-2 rounded-md border border-border/70 bg-background/60 px-2.5 py-1.5 text-xs text-muted-foreground">
          Live web search is unavailable in strict local-only mode. Scheduled runs
          will record truthful unavailability instead of fabricating external results.
        </p>
      )}

      <p className="mt-2 text-xs font-medium text-foreground">
        Persistence and scheduling are not yet confirmed. Reply &ldquo;Proceed&rdquo;
        to save and schedule this task, or reply with a different time, timezone, or agent.
      </p>
    </section>
  );
}

export function KarenAutomationReceiptCard({
  data,
  onOpenTasks,
  onOpenCronJobs,
}: {
  data: unknown;
  onOpenTasks?: () => void;
  onOpenCronJobs?: () => void;
}) {
  const receipt = parseAutomationReceipt(data);
  if (!receipt) return null;

  return (
    <section
      data-testid="karen-automation-receipt-card"
      aria-label="Persisted recurring task receipt"
      className="my-3 rounded-xl border border-emerald-500/40 bg-emerald-500/5 p-3 text-sm"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <p className="font-semibold text-foreground">{receipt.taskName}</p>
          <p className="text-xs text-muted-foreground">
            Persisted in PostgreSQL scheduler (`{receipt.schedule}` &middot; {receipt.timezoneId})
          </p>
        </div>
        <span className="inline-flex items-center rounded-full border border-emerald-500/50 bg-emerald-500/10 px-2.5 py-0.5 text-xs font-medium text-emerald-700 dark:text-emerald-300">
          {receipt.replayed ? "Already scheduled" : "Scheduled"}
        </span>
      </div>

      <dl className="mt-2.5 grid gap-1.5 text-xs text-muted-foreground sm:grid-cols-2">
        <div>
          <dt className="font-medium text-foreground">Task ID</dt>
          <dd className="break-all font-mono">{receipt.taskId}</dd>
        </div>
        <div>
          <dt className="font-medium text-foreground">Schedule ID</dt>
          <dd className="break-all font-mono">{receipt.cronId}</dd>
        </div>
        <div>
          <dt className="font-medium text-foreground">Next execution (local)</dt>
          <dd>{receipt.localDatetime}</dd>
        </div>
        <div>
          <dt className="font-medium text-foreground">Next execution (UTC)</dt>
          <dd className="font-mono">{receipt.timestampUtc}</dd>
        </div>
        <div>
          <dt className="font-medium text-foreground">Assigned agent</dt>
          <dd className="font-mono">{receipt.agent}</dd>
        </div>
        {receipt.webSearchAvailable === false && (
          <div>
            <dt className="font-medium text-foreground">Web search status</dt>
            <dd>Unavailable in local-only mode</dd>
          </div>
        )}
      </dl>

      {(onOpenTasks || onOpenCronJobs) && (
        <div className="mt-3 flex flex-wrap gap-2">
          {onOpenTasks && (
            <button
              type="button"
              onClick={onOpenTasks}
              className="min-h-9 rounded-lg border border-input bg-background px-3 py-1.5 text-xs font-medium text-foreground hover:bg-accent"
            >
              Open Task Management
            </button>
          )}
          {onOpenCronJobs && (
            <button
              type="button"
              onClick={onOpenCronJobs}
              className="min-h-9 rounded-lg border border-input bg-background px-3 py-1.5 text-xs font-medium text-foreground hover:bg-accent"
            >
              Open Schedules
            </button>
          )}
        </div>
      )}
    </section>
  );
}


// Save-only cards have no scheduling or execution controls.
function exactRecord(value: unknown, fields: string[]): Record<string, unknown> | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  return Object.keys(record).length === fields.length &&
    fields.every(field => Object.hasOwn(record, field)) ? record : null;
}

function canonicalUtc(value: unknown): string | null {
  if (typeof value !== "string" ||
      !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?\+00:00$/.test(value)) return null;
  const date = new Date(value);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 19) === value.slice(0, 19)
    ? value : null;
}

export function parseStandaloneTaskProposal(data: unknown) {
  const r = exactRecord(data, ["purpose", "primary_agent", "acceptance_criteria", "expires_at", "status", "persisted"]);
  if (!r) return null;
  const purpose = readBoundedString(r.purpose, 500);
  const agent = readBoundedString(r.primary_agent, 96);
  const expiry = canonicalUtc(r.expires_at);
  const criteria = r.acceptance_criteria;
  if (!purpose || !agent || !AGENT_ID_RE.test(agent) || !expiry ||
      typeof criteria !== "string" || criteria.length > 4000 ||
      Array.from(criteria).some(ch => ch.charCodeAt(0) < 32 && ch !== "\n" && ch !== "\t") ||
      r.status !== "awaiting_confirmation" || r.persisted !== false) return null;
  return { purpose, agent, expiry, criteria };
}

export function parseStandaloneTaskSaveReceipt(data: unknown) {
  const r = exactRecord(data, ["task_id", "task_name", "agent", "persisted_at", "status", "replayed"]);
  if (!r) return null;
  const id = readBoundedString(r.task_id, 37);
  const name = readBoundedString(r.task_name, 120);
  const agent = readBoundedString(r.agent, 96);
  const timestamp = canonicalUtc(r.persisted_at);
  if (!id || !/^task_[0-9a-f]{32}$/.test(id) || !name || !agent || !AGENT_ID_RE.test(agent) ||
      !timestamp || r.status !== "saved" || typeof r.replayed !== "boolean") return null;
  return { id, name, agent, timestamp, replayed: r.replayed };
}

export function KarenStandaloneTaskProposalCard({ data }: { data: unknown }) {
  const proposal = parseStandaloneTaskProposal(data);
  if (!proposal) return null;
  return <section aria-label="Standalone task proposal" data-testid="karen-standalone-task-proposal"
    className="my-3 min-w-0 rounded-xl border border-border/70 p-4 text-sm">
    <p className="text-xs text-muted-foreground">Standalone task proposal</p>
    <h3 className="mt-1 break-words font-semibold">{proposal.purpose}</h3>
    <dl className="mt-3 space-y-2">
      <div><dt className="text-xs text-muted-foreground">Primary agent</dt><dd className="break-all">{proposal.agent}</dd></div>
      <div><dt className="text-xs text-muted-foreground">Acceptance criteria</dt><dd className="whitespace-pre-wrap break-words">{proposal.criteria || "Not specified"}</dd></div>
      <div><dt className="text-xs text-muted-foreground">Original confirmation deadline (UTC)</dt><dd><time dateTime={proposal.expiry}>{proposal.expiry}</time></dd></div>
    </dl>
    <p className="mt-3 text-xs">Confirmation was required when proposed. This proposal did not save, schedule or run a task.</p>
    <p className="mt-1 text-xs text-muted-foreground">Only the current, unexpired proposal can be confirmed through chat. Historical cards do not grant permission.</p>
  </section>;
}

export function KarenStandaloneTaskSaveReceiptCard({ data }: { data: unknown }) {
  const receipt = parseStandaloneTaskSaveReceipt(data);
  if (!receipt) return null;
  return <section aria-label="Standalone task save receipt" data-testid="karen-standalone-task-save-receipt"
    className="my-3 min-w-0 rounded-xl border border-border/70 p-4 text-sm">
    <p className="text-xs text-muted-foreground">{receipt.replayed ? "Original save acknowledged" : "Task definition saved"}</p>
    <h3 className="mt-1 break-words font-semibold">{receipt.name}</h3>
    <dl className="mt-3 space-y-2">
      <div><dt className="text-xs text-muted-foreground">Primary agent</dt><dd className="break-all">{receipt.agent}</dd></div>
      <div><dt className="text-xs text-muted-foreground">Task ID</dt><dd className="break-all font-mono">{receipt.id}</dd></div>
      <div><dt className="text-xs text-muted-foreground">Original save time (UTC)</dt><dd><time dateTime={receipt.timestamp}>{receipt.timestamp}</time></dd></div>
    </dl>
    <p className="mt-3 text-xs">This save did not schedule or run the task. This receipt records the original save, not current task availability or status.</p>
  </section>;
}
