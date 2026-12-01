"use client";

/** Typed adapter only: backend owns ratings, revisions, receipts and eligibility. */
import { z } from "zod";
import apiClient, { isCurrentApiPrincipalScope, type ApiPrincipalScope } from "@/lib/api";

const uuid = z.string().regex(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
const rating = z.enum(["helpful", "not_helpful"]).nullable();
const targetSchema = z.object({ conversation_id: uuid, assistant_message_id: uuid }).strict();
const mutationSchema = targetSchema.extend({
  idempotency_key: uuid,
  expected_revision: z.number().int().min(0).max(Number.MAX_SAFE_INTEGER - 1),
  rating,
}).strict();
const stateSchema = targetSchema.extend({
  schema_version: z.literal(1),
  rating,
  revision: z.number().int().min(0).max(Number.MAX_SAFE_INTEGER),
}).strict().refine(value => value.revision !== 0 || value.rating === null);
const receiptSchema = targetSchema.extend({
  idempotency_key: uuid,
  rating,
  revision: z.number().int().min(1).max(Number.MAX_SAFE_INTEGER),
}).strict();
const committedSchema = z.object({
  schema_version: z.literal(1),
  committed: z.literal(true),
  receipt: receiptSchema,
}).strict();

export type FeedbackTarget = Readonly<z.infer<typeof targetSchema>>;
export type FeedbackRating = z.infer<typeof rating>;
export type FeedbackMutation = Readonly<z.infer<typeof mutationSchema>>;
export type FeedbackState = Readonly<z.infer<typeof stateSchema>>;
export type FeedbackReceipt = Readonly<z.infer<typeof receiptSchema>>;

export class FeedbackProtocolError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "FeedbackProtocolError";
  }
}

function assertActive(scope: ApiPrincipalScope, signal: AbortSignal): void {
  if (signal.aborted || !isCurrentApiPrincipalScope(scope)) {
    throw new FeedbackProtocolError("Feedback request scope changed.");
  }
}

function sameTarget(a: FeedbackTarget, b: FeedbackTarget): boolean {
  return a.conversation_id === b.conversation_id && a.assistant_message_id === b.assistant_message_id;
}

const capabilitySchema = z.object({
  schema_version: z.literal(1),
  mutation_enabled: z.boolean(),
}).strict();

/** An authenticated feature hint, not a grant of response-specific access. */
export async function readFeedbackCapability(
  scope: ApiPrincipalScope, signal: AbortSignal,
): Promise<boolean> {
  assertActive(scope, signal);
  const raw = await apiClient.readResponseFeedbackCapabilities(scope, signal);
  assertActive(scope, signal);
  const parsed = capabilitySchema.safeParse(raw);
  if (!parsed.success) throw new FeedbackProtocolError("Feedback capability was not verified.");
  return parsed.data.mutation_enabled;
}

/** No local state or receipt replay is used to infer the current rating. */
export async function readFeedback(
  target: FeedbackTarget, scope: ApiPrincipalScope, signal: AbortSignal,
): Promise<FeedbackState> {
  const parsed = targetSchema.safeParse(target);
  if (!parsed.success) throw new FeedbackProtocolError("Invalid feedback target.");
  assertActive(scope, signal);
  const raw = await apiClient.readResponseFeedback(
    parsed.data.conversation_id, parsed.data.assistant_message_id, scope, signal,
  );
  assertActive(scope, signal);
  const state = stateSchema.safeParse(raw);
  if (!state.success || !sameTarget(parsed.data, state.data)) {
    throw new FeedbackProtocolError("Current feedback state was not verified.");
  }
  return Object.freeze(state.data);
}

/** A single attempt. Retain the original immutable request for deliberate replay. */
export async function submitFeedback(
  request: FeedbackMutation, scope: ApiPrincipalScope, signal: AbortSignal,
): Promise<FeedbackReceipt> {
  const parsed = mutationSchema.safeParse(request);
  if (!parsed.success) throw new FeedbackProtocolError("Invalid feedback mutation.");
  const original = parsed.data;
  assertActive(scope, signal);
  const raw = await apiClient.post<unknown>(
    "/api/chat/ag-ui/feedback/mutations", original, { signal }, scope,
  );
  assertActive(scope, signal);
  const result = committedSchema.safeParse(raw);
  if (!result.success) throw new FeedbackProtocolError("Feedback commit outcome is unverified.");
  const receipt = result.data.receipt;
  if (!sameTarget(original, receipt) || receipt.idempotency_key !== original.idempotency_key ||
      receipt.rating !== original.rating || receipt.revision !== original.expected_revision + 1) {
    throw new FeedbackProtocolError("Feedback commit receipt does not match the request.");
  }
  // A historical committed receipt is deliberately not a FeedbackState.
  return Object.freeze(receipt);
}
