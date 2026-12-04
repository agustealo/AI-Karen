// Shared pure validation for native cards and same-origin observed-event reads.
export const AGENT_ID_RE = /^[A-Za-z0-9_.-]{1,96}$/;

export function readBoundedString(value: unknown, maxLen: number): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > maxLen) return null;
  for (let i = 0; i < trimmed.length; i += 1) {
    if (trimmed.charCodeAt(i) < 32) return null;
  }
  return trimmed;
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

