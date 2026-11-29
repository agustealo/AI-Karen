import type { Page, Locator } from "@playwright/test";
import { expect, test } from "./fixtures/verified-search-deployment";
import { randomUUID } from "node:crypto";

// This test enters real credentials and reads persisted user content.
// Never record its browser state, regardless of the runner configuration.
test.use({ trace: "off", screenshot: "off", video: "off" });

/**
 * Opt-in, live authenticated acceptance against a sanitized deployment.
 * Reads an existing canonical conversation. Never intercepts APIs, fabricates
 * persistence, creates synthetic assistant messages, or records credentials.
 */
const required = process.env.KAREN_HISTORY_ACCEPTANCE_REQUIRED === "true";
const email = process.env.KAREN_UX_EMAIL;
const password = process.env.KAREN_UX_PASSWORD;
const conversationId = process.env.KAREN_HISTORY_CONVERSATION_ID;

type SearchHit = { conversation_id: string; match_kind: "title" | "message"; message_id: string | null; excerpt: string };
type SearchPage = { hits: SearchHit[]; has_more: boolean };

// Observe the genuine browser request; never intercept or synthesize search.
async function submitSearch(page: Page, chat: Locator, origin: string, text: string): Promise<SearchPage> {
  await chat.getByRole("searchbox", { name: "Find a conversation" }).fill(text);
  const responsePromise = page.waitForResponse(response =>
    new URL(response.url()).origin === origin &&
    new URL(response.url()).pathname === "/api/conversations/search" &&
    response.request().method() === "POST",
  );
  await chat.getByRole("button", { name: "Search", exact: true }).click();
  const response = await responsePromise;
  expect(response.ok(), "The real authenticated search must succeed").toBe(true);
  expect(response.headers()["cache-control"]).toContain("no-store");
  const result = await response.json() as SearchPage;
  expect(Array.isArray(result.hits)).toBe(true);
  expect(typeof result.has_more).toBe("boolean");
  return result;
}

test("reopening an owned conversation preserves its saved answer and execution receipt", async ({ page }) => {
  // Verify the actual rendered assistant-ui, not a runner-side build flag.
  // A legacy-only deployment fails at the chat visibility assertion below.
  if (required && (!email || !password || !conversationId)) {
    throw new Error("Live history acceptance requires credentials and KAREN_HISTORY_CONVERSATION_ID");
  }
  test.skip(!email || !password || !conversationId, "Requires an approved sanitized conversation fixture");
  if (!email || !password || !conversationId) return;

  // Block cross-origin redirects before entering approved acceptance credentials.
  const approvedUrl = process.env.KAREN_BASE_URL;
  if (!approvedUrl) throw new Error("Approved history deployment URL is required");
  const approved = new URL(approvedUrl);
  if (
    approved.protocol !== "https:" || approved.username || approved.password ||
    approved.pathname !== "/" || approved.search || approved.hash
  ) {
    throw new Error("Approved history deployment must be a clean HTTPS origin");
  }
  await page.goto("/login");
  expect(new URL(page.url()).origin).toBe(approved.origin);
  await page.getByRole("textbox", { name: "Email" }).fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(new RegExp("/dashboard(?:[/?#]|$)"), { timeout: 30_000 });
  expect(new URL(page.url()).origin).toBe(approved.origin);

  const response = await page.request.get(
    `/api/conversations/${encodeURIComponent(conversationId)}`,
  );
  expect(response.ok(), "The authenticated API must authorize the exact conversation").toBe(true);
  const stored = await response.json() as {
    id: string;
    title?: string;
    messages?: Array<{ id: string; role: string; content: string; metadata?: Record<string, unknown>; structured_content?: { presentation?: { component_type?: string } } }>;
  };
  expect(stored.id).toBe(conversationId);
  expect(Array.isArray(stored.messages)).toBe(true);
  const assistant = stored.messages?.find(message =>
    message.role === "assistant" &&
    typeof message.metadata?.actual_provider === "string" &&
    message.metadata.actual_provider.trim().length > 0 &&
    typeof message.metadata?.actual_model === "string" &&
    message.metadata.actual_model.trim().length > 0 &&
    typeof message.metadata?.response_source === "string" &&
    message.metadata.response_source.trim().length > 0 &&
    typeof message.structured_content?.presentation?.component_type === "string",
  );
  expect(assistant, "Fixture must include an actual persisted execution receipt").toBeDefined();
  if (!assistant) return;
  const surface = assistant.structured_content?.presentation as
    | { component_type?: string; data?: { layout?: string; items?: Array<{ component_type?: string; presentation_id?: string; evidence_ref?: string }>; evidence_refs?: string[] } }
    | undefined;
  const kind = surface?.component_type;
  const layoutReceipt = assistant.metadata?.presentation_layout_provenance as
    | { provider?: string; model?: string; response_source?: string; part_ids?: string[] }
    | undefined;
  if (kind === "surface.composition" && layoutReceipt) {
    expect(layoutReceipt.provider?.trim()).toBeTruthy();
    expect(layoutReceipt.model?.trim()).toBeTruthy();
    expect(layoutReceipt.response_source).toBe("surface_layout_model");
    expect(layoutReceipt.part_ids).toEqual(
      surface?.data?.items?.map(item => item.presentation_id),
    );
  }
  if (kind === "surface.composition") {
    const parts = surface?.data?.items || [];
    expect(["stack", "grid"]).toContain(surface?.data?.layout);
    expect(parts.length).toBeGreaterThan(0);
    expect(new Set(parts.map(part => part.presentation_id)).size).toBe(parts.length);
    expect(parts.every(part => typeof part.evidence_ref === "string" && !!part.evidence_ref)).toBe(true);
    if (surface?.data?.evidence_refs) {
      expect(new Set(surface.data.evidence_refs)).toEqual(new Set(parts.map(part => part.evidence_ref)));
    }
  }
  const presentationTestId: Record<string, string> = {
    "planner.task_list": "karen-planner-task-list",
    "weather.observation": "karen-weather-presentation",
    "weather.comparison": "karen-weather-comparison",
    "time.observation": "karen-time-presentation",
    "surface.composition": "karen-composed-surface",
  };
  expect(kind && presentationTestId[kind],
    "Acceptance fixture must contain a persisted allowlisted presentation").toBeTruthy();
  if (!kind || !presentationTestId[kind]) return;

  const chat = page.getByTestId("karen-copilot-consumer-chat");
  await expect(chat).toBeVisible({ timeout: 30_000 });
  await chat.getByRole("button", { name: "Find conversations" }).click();
  // A title-only filter cannot satisfy this test. The approved sanitized
  // fixture must contain a stored user-message phrase absent from its title.
  const title = stored.title || "";
  const phrase = (stored.messages || [])
    .filter(message => message.role === "user" && typeof message.content === "string")
    .map(message => Array.from(message.content.trim()).slice(0, 120).join("").trim())
    .find(text => text.length >= 12 && !title.toLowerCase().includes(text.toLowerCase()));
  if (!phrase) throw new Error("Approved history fixture needs a distinctive saved user-message phrase");
  const missing = await submitSearch(page, chat, approved.origin, "recall-absent-" + randomUUID());
  expect(missing.hits.length, "Absent search must return an empty authorized page").toBe(0);
  expect(missing.has_more).toBe(false);
  await expect(chat.getByText("No matching eligible conversations.")).toBeVisible();

  const matching = await submitSearch(page, chat, approved.origin, phrase);
  const hit = matching.hits.find(row => row.conversation_id === conversationId);
  expect(!!hit, "Approved fixture message must be discoverable in the bounded first page").toBe(true);
  if (!hit) throw new Error("Approved history fixture was not found by message content");
  expect(hit.match_kind).toBe("message");
  const matchingMessageIds = (stored.messages || [])
    .filter(message => (message.role === "user" || message.role === "assistant") &&
      typeof message.content === "string" && message.content.toLowerCase().includes(phrase.toLowerCase()))
    .map(message => message.id);
  expect(typeof hit.message_id === "string" && matchingMessageIds.includes(hit.message_id),
    "Search must identify a real matching stored message").toBe(true);
  expect(hit.excerpt.toLowerCase().includes(phrase.toLowerCase()),
    "Returned excerpt must include the actual match").toBe(true);
  const ownedConversation = chat.getByRole("group", { name: "Matching conversations" })
    .locator('button[data-conversation-id="' + conversationId + '"]');
  await expect(ownedConversation).toContainText("Message match");
  await expect(ownedConversation).toHaveCount(1);
  await ownedConversation.click();

  // This acceptance must exercise the mounted CopilotKit consumer, not a
  // retired assistant-ui host. A blocked rich restore cannot pass as text.
  await expect(chat.getByText(assistant.content, { exact: true })).toBeVisible();
  await expect(chat.getByTestId("karen-read-only-transcript")).toHaveCount(0);
  const receipt = chat.getByTestId("karen-restored-execution-receipt");
  await expect(receipt.first()).toBeVisible();
  await expect(chat.getByTestId(presentationTestId[kind]).first()).toBeVisible();
  if (kind === "surface.composition") {
    const rendered = chat.getByTestId("karen-composed-surface").first();
    const childTestId: Record<string, string> = {
      "planner.task_list": "karen-planner-task-list",
      "weather.observation": "karen-weather-presentation",
      "weather.comparison": "karen-weather-comparison",
      "time.observation": "karen-time-presentation",
    };
    for (const item of surface?.data?.items || []) {
      expect(childTestId[item.component_type || ""]).toBeTruthy();
      await expect(rendered.getByTestId(childTestId[item.component_type || ""]).first()).toBeVisible();
    }
  }
  await receipt.first().locator("summary").click();
  await expect(receipt.first()).toContainText(String(assistant.metadata?.actual_model));
  await expect(receipt.first()).toContainText(String(assistant.metadata?.actual_provider));
  await expect(receipt.first()).toContainText(String(assistant.metadata?.response_source));

  // Reload verifies API-backed restoration, not only in-memory thread state.
  await page.reload();
  const reopened = page.getByTestId("karen-copilot-consumer-chat");
  await expect(reopened).toBeVisible({ timeout: 30_000 });
  await reopened.getByRole("button", { name: "Find conversations" }).click();
  const replayedSearch = await submitSearch(page, reopened, approved.origin, phrase);
  const replayedHit = replayedSearch.hits.find(row => row.conversation_id === conversationId);
  expect(replayedHit?.match_kind).toBe("message");
  expect(replayedHit?.message_id === hit.message_id,
    "Read-only search must preserve matching message identity after reload").toBe(true);
  const reopenedOwnedConversation = reopened.getByRole("group", { name: "Matching conversations" })
    .locator('button[data-conversation-id="' + conversationId + '"]');
  await expect(reopenedOwnedConversation).toHaveCount(1);
  await reopenedOwnedConversation.click();
  await expect(reopened.getByText(assistant.content, { exact: true }))
    .toBeVisible({ timeout: 30_000 });
  const restoredReceipt = reopened.getByTestId("karen-restored-execution-receipt").first();
  await expect(restoredReceipt).toBeVisible();
  await expect(reopened.getByTestId(presentationTestId[kind]).first()).toBeVisible();
  await restoredReceipt.locator("summary").click();
  await expect(restoredReceipt).toContainText(String(assistant.metadata?.actual_model));
  await expect(restoredReceipt).toContainText(String(assistant.metadata?.actual_provider));
  await expect(restoredReceipt).toContainText(String(assistant.metadata?.response_source));
});
