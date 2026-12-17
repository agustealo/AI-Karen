/** Exact connection locator wire projection. Not a policy or an execution grant. */
export type ModelConnection = Readonly<
  { scope: "shared"; provider: string; model: string; credential_id: null } |
  { scope: "personal"; provider: string; model: string; credential_id: string }
>;
export type ConnectionObservation = Readonly<{
  submissionId: string;
  binding_source: "admitted" | "prepared_retry" | "not_admitted";
  source_submission_id: string | null;
  model_connection_selection: ModelConnection | null;
  connection_check: "current_consent" | "unavailable" | "not_applicable";
}>;

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown> : null;
}
function exact(pattern: RegExp, value: unknown): value is string {
  return typeof value === "string" && pattern.exec(value)?.[0] === value;
}
export function validConnectionCredential(value: unknown): value is string {
  return exact(/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/, value)
    && value !== "00000000-0000-0000-0000-000000000000";
}
export function parseModelConnection(value: unknown): ModelConnection | null {
  const row = record(value);
  if (!row || Object.keys(row).length !== 4 ||
      !exact(/^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,99}$/, row.provider) ||
      !exact(/^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$/, row.model) ||
      row.provider.toLowerCase() === "auto" || row.model.toLowerCase() === "auto") return null;
  if (row.scope === "shared" && row.credential_id === null) {
    return { scope: "shared", provider: row.provider, model: row.model, credential_id: null };
  }
  if (row.scope === "personal" && validConnectionCredential(row.credential_id)) {
    return { scope: "personal", provider: row.provider, model: row.model, credential_id: row.credential_id };
  }
  return null;
}
export function parseConnectionObservation(value: unknown, id: string): ConnectionObservation | null {
  const row = record(value);
  const draft = /^(?:draft-v1-([1-9][0-9]{0,15})|draft-v2-([1-9][0-9]{0,15})-([a-f0-9]{64}))$/.exec(id);
  const revision = draft ? Number(draft[1] ?? draft[2]) : NaN;
  if (!row || Object.keys(row).length !== 5 || !draft || draft[0] !== id ||
      !Number.isSafeInteger(revision) || revision > Number.MAX_SAFE_INTEGER - 1 ||
      row.submissionId !== id) return null;
  const source = row.binding_source;
  const sourceId = row.source_submission_id;
  const previous = revision > 1
    ? draft[1] ? "draft-v1-" + (revision - 1) : "draft-v2-" + (revision - 1) + "-" + draft[3] : null;
  if (source !== "admitted" && source !== "prepared_retry" && source !== "not_admitted") return null;
  if ((source === "admitted" && sourceId !== id) ||
      (source === "prepared_retry" && (previous === null || sourceId !== previous)) ||
      (source === "not_admitted" && (sourceId !== null || row.model_connection_selection !== null))) return null;
  const selection = row.model_connection_selection === null ? null : parseModelConnection(row.model_connection_selection);
  if (row.model_connection_selection !== null && !selection) return null;
  const check = row.connection_check;
  if (selection?.scope === "personal") {
    if (!draft[1] || (check !== "current_consent" && check !== "unavailable")) return null;
  } else if (check !== "not_applicable") return null;
  return {
    submissionId: id, binding_source: source, source_submission_id: sourceId as string | null,
    model_connection_selection: selection, connection_check: check,
  };
}
export function sameModelConnection(a: ModelConnection | null, b: ModelConnection | null): boolean {
  return a === null || b === null ? a === b :
    a.scope === b.scope && a.provider === b.provider && a.model === b.model && a.credential_id === b.credential_id;
}
export type PersonalConnectionPage = {
  policy_enabled: boolean;
  connections: Extract<ModelConnection, {scope: "personal"}>[];
  next_cursor: string | null;
  runtime_authorized: false;
};
export function parsePersonalConnectionPage(value: unknown, after: string | null): PersonalConnectionPage | null {
  const row = record(value);
  if (!row || Object.keys(row).length !== 4 || row.runtime_authorized !== false ||
      typeof row.policy_enabled !== "boolean" || !Array.isArray(row.connections) ||
      row.connections.length > 50 ||
      (row.next_cursor !== null && (!validConnectionCredential(row.next_cursor) ||
        (after !== null && row.next_cursor <= after)))) return null;
  const connections: PersonalConnectionPage["connections"] = [];
  let previous = after;
  for (const value of row.connections) {
    const selection = parseModelConnection(value);
    if (selection?.scope !== "personal" || (previous !== null && selection.credential_id <= previous) ||
        (typeof row.next_cursor === "string" && selection.credential_id > row.next_cursor)) return null;
    connections.push(selection);
    previous = selection.credential_id;
  }
  if (!row.policy_enabled && (connections.length || row.next_cursor !== null)) return null;
  return { policy_enabled: row.policy_enabled, connections, next_cursor: row.next_cursor as string | null, runtime_authorized: false };
}
