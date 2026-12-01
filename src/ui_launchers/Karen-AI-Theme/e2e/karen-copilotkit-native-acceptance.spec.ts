import { expect, test } from "./fixtures/verified-search-deployment";
import { readAuthorizedSameOriginJson, seedApprovedAcceptanceDraft, signInApprovedKaren } from "./fixtures/approved-karen-login";
import type { APIRequestContext, Route } from "@playwright/test";
import { createHash } from "node:crypto";

// This visits a REAL isolated candidate on a sanitized reviewed deployment.
// Default scenarios never execute a model. One separately operator-approved
// test uses a disposable real model run and retained canonical audit evidence.
// No mocking, credential recording, traces, or browser-state uploads.
test.use({ trace: "off", screenshot: "off", video: "off" });

const required = process.env.KAREN_COPILOTKIT_NATIVE_ACCEPTANCE_REQUIRED === "true";
const retryRequired = process.env.KAREN_KEXP_RETRY_ACCEPTANCE_REQUIRED === "true";
const retryLostResponse = process.env.KAREN_KEXP_RETRY_LOST_RESPONSE_REQUIRED === "true";
const retryAttachment = process.env.KAREN_KEXP_RETRY_ATTACHMENT_REQUIRED === "true";
if (retryAttachment && !retryRequired) {
  throw new Error("Attachment-bound retry proof requires explicit KEXP retry acceptance");
}
if (retryLostResponse && !retryRequired) {
  throw new Error("Lost retry response proof requires explicit KEXP retry acceptance");
}
if (retryRequired && (!required ||
    process.env.KAREN_COPILOTKIT_LIVE_STOP_REQUIRED !== "true" ||
    process.env.KAREN_SANITIZED_ACCOUNT !== "true" ||
    process.env.KAREN_SEARCH_ACCEPTANCE_PLATFORM !== "docker" ||
    !/^[0-9a-f]{40}$/.test(process.env.KAREN_CHAT_BOOT_REVISION || ""))) {
  throw new Error("KEXP retry proof requires approved signed Docker native acceptance, exact revision, sanitized account and explicit live Stop opt-in");
}
const email = process.env.KAREN_UX_EMAIL;
const password = process.env.KAREN_UX_PASSWORD;
const conversationId = process.env.KAREN_HISTORY_CONVERSATION_ID;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const text = "CK-07E8 approved unsent draft verification";
const elsewhere = "CK-07E8 verified other-tab CAS change";
const competing = "CK-07E8 local stale unsent text";
test.setTimeout(120000);
const RUN_ID = /^[A-Za-z0-9_-]{1,100}$/;

// Explicitly include all known browser-side inference transports. A new
// bypass should fail the test, never be invisible to a single SDK path check.
function isInferenceRequest(url: string): boolean {
  const pathname = new URL(url).pathname;
  return pathname === "/api/copilotkit/agent/default/run" ||
    pathname === "/api/chat/ag-ui" ||
    pathname === "/api/chat/stream" ||
    pathname === "/api/chat";
}

function requireApprovedNativeFixture() {
  if (required && (!email || !password || !conversationId || !UUID.test(conversationId))) {
    throw new Error("Native CopilotKit proof requires approved credentials and owned conversation UUID");
  }
  test.skip(!email || !password || !conversationId || !UUID.test(conversationId),
    "Only runs with explicit approved sanitized browser fixtures");
}


/** Clear only a draft value deliberately written by this sanitized suite.
 * Every cleanup uses the latest backend revision and refuses arbitrary edits.
 */
async function clearOnlyOwnAcceptanceDraft(
  request: APIRequestContext, url: string, ownValues: readonly string[],
) {
  const response = await request.get(url);
  expect(response.status(), "Cleanup must reread canonical draft").toBe(200);
  const current = await response.json() as { text: string; revision: number };
  expect(Number.isSafeInteger(current.revision)).toBe(true);
  if (!ownValues.includes(current.text)) return;
  const clear = await request.put(url, {
    data: { text: "", expected_revision: current.revision },
  });
  expect(clear.status(), "Sanitized draft cleanup must be CAS-confirmed").toBe(200);
  const receipt = await clear.json() as { text: string; revision: number };
  expect(receipt.text).toBe("");
  expect(receipt.revision).toBe(current.revision + 1);
}

test("CK-07E8 native controlled view retains an authenticated draft without starting inference", async ({ page }) => {
  requireApprovedNativeFixture();
  if (!email || !password || !conversationId) return;

  await signInApprovedKaren(page, email, password);
  const draftUrl = "/api/conversations/" + encodeURIComponent(conversationId) + "/draft";
  const initial = await page.request.get(draftUrl);
  expect(initial.status(), "Owned canonical draft must be reachable").toBe(200);
  const initialDraft = await initial.json() as { text: string; revision: number };
  expect(initialDraft.text, "Only a dedicated sanitized blank draft may be modified").toBe("");
  expect(Number.isSafeInteger(initialDraft.revision)).toBe(true);

  try {
    let runs = 0;
    page.context().on("request", request => {
      if (request.method() === "POST" && isInferenceRequest(request.url())) {
        runs += 1;
      }
    });

    const css = await page.request.get("/vendor/copilotkit-v2.css");
    expect(css.status(), "Pinned native SDK stylesheet must be served locally").toBe(200);
    expect(css.headers()["content-type"]).toContain("text/css");
    await page.goto("/acceptance/copilotkit/" + encodeURIComponent(conversationId));
    const candidate = page.getByTestId("karen-copilot-controlled-chat");
    await expect(candidate).toBeVisible({ timeout: 30000 });
    await expect(page.getByTestId("karen-copilot-persona-footer")).toBeVisible();
    await expect(page.getByTestId("karen-assistant-ui-chat")).toHaveCount(0);
    expect(runs, "Mount must never automatically start a model").toBe(0);

    const composer = candidate.locator("textarea").first();
    await expect(composer).toBeVisible();
    await composer.focus();
    await expect(composer).toBeFocused();
    await composer.fill(text);

    await expect.poll(async () => {
      const response = await page.request.get(draftUrl);
      expect(response.status()).toBe(200);
      const value = await response.json() as { text: string };
      return value.text;
    }, { timeout: 15000 }).toBe(text);
    expect(runs, "Typing and saving a draft must not start a model").toBe(0);

    await page.reload();
    const restored = page.getByTestId("karen-copilot-controlled-chat").locator("textarea").first();
    await expect(restored).toHaveValue(text, { timeout: 30000 });
    expect(runs, "Reload must restore history and draft without inference").toBe(0);

    // Leave no acceptance artifact in the canonical draft store.
    await restored.fill("");
    await expect.poll(async () => {
      const response = await page.request.get(draftUrl);
      expect(response.status()).toBe(200);
      const value = await response.json() as { text: string };
      return value.text;
    }, { timeout: 15000 }).toBe("");
    expect(runs).toBe(0);

    // The same authenticated backend preference must govern the native footer.
    const personaResponse = await page.request.get("/api/personas/preferences/me");
    expect(personaResponse.status(), "Native persona preference must be backend-owned").toBe(200);
    const persona = await personaResponse.json() as {
      active_persona_id: string | null; show_persona_selector: boolean;
    };
    expect(typeof persona.show_persona_selector).toBe("boolean");
    const selector = page.getByRole("combobox", { name: "Active Karen persona" });
    if (persona.show_persona_selector) {
      await expect(selector).toBeVisible();
      await expect(selector).toHaveValue(persona.active_persona_id ?? "");
    } else {
      await expect(selector).toHaveCount(0);
    }

    // Desktop evidence is intentionally collapsed until explicitly opened.
    // Inspecting it must not submit or start a new inference.
    await page.setViewportSize({ width: 1440, height: 900 });
    const desktopContext = page.getByTestId("karen-copilot-response-context");
    const showContext = desktopContext.getByRole("button", { name: "Show response context" });
    await expect(showContext).toBeVisible();
    await expect(showContext).toHaveAttribute("aria-expanded", "false");
    await showContext.click();
    const hideContext = desktopContext.getByRole("button", { name: "Hide response context" });
    await expect(hideContext).toBeVisible();
    await expect(hideContext).toHaveAttribute("aria-expanded", "true");
    const desktopDeck = desktopContext.locator(
      '[data-testid="conversation-context-rail"], [data-testid="karen-copilot-rail-unverified"]',
    );
    await expect(desktopDeck).toHaveCount(1);
    await expect(desktopDeck).toBeVisible();
    await hideContext.click();
    await expect(desktopDeck).toHaveCount(0);
    await expect(showContext).toBeVisible();
    expect(runs).toBe(0);

    // Responsive geometry is read-only and must not submit, reflow offscreen or
    // hide access to the shared native composer at a mobile viewport width.
    await page.setViewportSize({ width: 375, height: 812 });
    const mobileIntelligence = page.getByTestId("karen-copilot-mobile-intelligence");
    await expect(mobileIntelligence).toBeVisible();
    const intelligenceToggle = mobileIntelligence.locator("summary");
    await expect(intelligenceToggle).toContainText("Response context");
    await intelligenceToggle.click();
    await expect(mobileIntelligence).toHaveAttribute("open", "");
    const verifiedMobileDeck = mobileIntelligence.getByTestId("conversation-context-rail");
    const unverifiedMobileDeck = mobileIntelligence.getByTestId("karen-copilot-rail-unverified");
    const verifiedCount = await verifiedMobileDeck.count();
    const unverifiedCount = await unverifiedMobileDeck.count();
    expect(verifiedCount + unverifiedCount,
      "Mobile deck must show canonical verified insight or an explicit unverified state").toBe(1);
    if (verifiedCount) await expect(verifiedMobileDeck).toBeVisible();
    else await expect(unverifiedMobileDeck).toBeVisible();
    await intelligenceToggle.click();
    await expect(mobileIntelligence).not.toHaveAttribute("open", "");
    await expect(restored).toBeVisible();
    await expect(page.getByTestId("karen-copilot-persona-footer")).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth))
      .toBeLessThanOrEqual(375);
    expect(runs).toBe(0);

    // The real consumer dashboard now uses the same canonical CopilotKit shell.
    // Navigation must never trigger an implicit model execution.
    await page.goto("/dashboard");
    await expect(page.getByTestId("karen-copilot-consumer-chat")).toBeVisible({ timeout: 30000 });
    await expect(page.getByTestId("karen-assistant-ui-chat")).toHaveCount(0);
    expect(runs, "Dashboard navigation must not start inference").toBe(0);
  } finally {
    await clearOnlyOwnAcceptanceDraft(page.request, draftUrl, [text]);
  }
});

test("CK-07E8 a stale second browser tab cannot overwrite an authenticated draft", async ({ page }) => {
  requireApprovedNativeFixture();
  if (!email || !password || !conversationId) return;
  await signInApprovedKaren(page, email, password);
  const draftUrl = "/api/conversations/" + encodeURIComponent(conversationId) + "/draft";
  const candidateUrl = "/acceptance/copilotkit/" + encodeURIComponent(conversationId);
  const initial = await page.request.get(draftUrl);
  expect(initial.status()).toBe(200);
  const base = await initial.json() as { text: string; revision: number };
  expect(base.text, "Use an isolated empty sanitized test draft").toBe("");
  expect(Number.isSafeInteger(base.revision)).toBe(true);

  let runs = 0;
  page.context().on("request", request => {
    if (request.method() === "POST" && isInferenceRequest(request.url())) {
      runs += 1;
    }
  });
  await page.goto(candidateUrl);
  await expect(page.getByTestId("karen-copilot-controlled-chat")).toBeVisible();

  const tab = await page.context().newPage();
  try {
    await tab.goto(candidateUrl);
    const native = tab.getByTestId("karen-copilot-controlled-chat");
    await expect(native).toBeVisible();
    const composer = native.locator("textarea").first();
    await expect(composer).toHaveValue("");
    await tab.bringToFront();
    await composer.focus();
    await expect(composer).toBeFocused();

    // A real authenticated same-origin request from the FIRST browser tab
    // advances the canonical revision while the SECOND tab remains focused.
    // This guarantees the second tab's loaded revision is stale without mock
    // responses, artificial delays or an unauthorized forged server receipt.
    const otherTabWrite = await page.evaluate(async ({ url, value, revision }) => {
      const response = await fetch(url, {
        method: "PUT",
        headers: { "content-type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ text: value, expected_revision: revision }),
      });
      if (!response.ok) return { status: response.status, text: "", revision: -1 };
      const result = await response.json() as { text: string; revision: number };
      return { status: response.status, ...result };
    }, { url: draftUrl, value: elsewhere, revision: base.revision });
    expect(otherTabWrite).toEqual({
      status: 200, text: elsewhere, revision: base.revision + 1,
    });

    const rejectedStalePut = tab.waitForResponse(response =>
      response.request().method() === "PUT" &&
      new URL(response.url()).pathname === draftUrl &&
      response.status() === 409,
      { timeout: 15000 },
    );
    await composer.fill(competing);
    await rejectedStalePut;
    await expect(tab.getByTestId("karen-copilot-unsynced-draft"))
      .toBeVisible({ timeout: 15000 });
    await expect(tab.getByRole("alert"))
      .toContainText("Draft changed in another window");
    await expect(tab.getByRole("textbox", { name: "Unsynced draft, copy before reload" }))
      .toHaveValue(competing);
    const saved = await page.request.get(draftUrl);
    expect(saved.status()).toBe(200);
    const savedValue = await saved.json() as { text: string; revision: number };
    expect(savedValue).toEqual({
      text: elsewhere, revision: base.revision + 1,
    });
    expect(runs, "Draft conflict cannot trigger an AI run").toBe(0);

    // Recovery must be an explicit user decision, with a fresh authenticated
    // read rather than silently overwriting the other tab's saved text.
    await tab.getByRole("button", {
      name: "Reload saved draft (discard local changes)",
    }).click();
    await expect(tab.getByTestId("karen-copilot-controlled-chat"))
      .toBeVisible({ timeout: 15000 });
    await expect(tab.getByTestId("karen-copilot-controlled-chat").locator("textarea").first())
      .toHaveValue(elsewhere);
    expect(runs).toBe(0);
  } finally {
    await tab.close();
    await clearOnlyOwnAcceptanceDraft(page.request, draftUrl, [elsewhere, competing]);
  }
});

// A microphone-permission denial is a browser-level safety scenario, not a
// simulated transcript. Do not record or send any audio, start an LLM, or
// change a user's persona/draft state.
test("CK-07E8 denied local microphone permission never transcribes or starts an agent", async ({ page }) => {
  requireApprovedNativeFixture();
  if (!email || !password || !conversationId) return;
  await signInApprovedKaren(page, email, password);

  const capabilities = await page.request.get("/api/voice/capabilities");
  expect(capabilities.status(), "Voice capability must be reported by Karen's real backend").toBe(200);
  const voice: unknown = await capabilities.json();
  expect(voice && typeof voice === "object" && !Array.isArray(voice)).toBe(true);
  const advertised = voice as { status?: unknown; transcription_available?: unknown };
  expect(typeof advertised.status).toBe("string");
  expect(typeof advertised.transcription_available).toBe("boolean");

  // An intentionally disabled backend is not a voice parity success.
  test.skip(advertised.status !== "ready" || advertised.transcription_available !== true,
    "Local transcription is disabled on this approved deployment; permission proof remains unverified");

  const origin = new URL(process.env.KAREN_BASE_URL!).origin;
  await page.context().grantPermissions([], { origin });
  const forbidden: string[] = [];
  page.context().on("request", request => {
    if (request.method() !== "POST") return;
    const path = new URL(request.url()).pathname;
    if (isInferenceRequest(request.url()) || path.startsWith("/api/voice/")) {
      forbidden.push(path);
    }
  });

  await page.goto("/acceptance/copilotkit/" + encodeURIComponent(conversationId));
  await expect(page.getByTestId("karen-copilot-controlled-chat")).toBeVisible();
  const controls = page.getByTestId("karen-copilot-voice-controls");
  await expect(controls).toBeVisible();
  const start = controls.getByRole("button", { name: "Start local dictation" });
  await expect(start).toBeEnabled();

  const draftUrl = "/api/conversations/" + encodeURIComponent(conversationId) + "/draft";
  const draftBefore = await page.request.get(draftUrl);
  expect(draftBefore.status()).toBe(200);
  const savedBefore = await draftBefore.json() as { text: string; revision: number };
  expect(typeof savedBefore.text).toBe("string");
  expect(Number.isSafeInteger(savedBefore.revision)).toBe(true);

  await start.click();
  await expect(controls.getByRole("alert"))
    .toContainText("Microphone access was denied or unavailable.");
  await expect(controls.getByRole("button", { name: "Start local dictation" }))
    .toHaveAttribute("aria-pressed", "false");
  expect(forbidden, "Permission denial must not submit audio or trigger a model").toEqual([]);

  const draftAfter = await page.request.get(draftUrl);
  expect(draftAfter.status()).toBe(200);
  expect(await draftAfter.json(), "Microphone denial must not modify the canonical draft")
    .toEqual(savedBefore);
});

/**
 * This is a deliberate mutation of the sanitized acceptance principal's own
 * persona preference, so it requires a separate explicit operator opt-in.
 * Never mutate a consumer's persona and never infer a model response here.
 */
test("CK-07E8 native persona selection persists a canonical revision and restores it", async ({ page }) => {
  requireApprovedNativeFixture();
  test.skip(process.env.KAREN_COPILOTKIT_PERSONA_MUTATION_REQUIRED !== "true",
    "Persona write acceptance requires explicit sanitized-principal approval");
  if (!email || !password || !conversationId) return;

  await signInApprovedKaren(page, email, password);
  const endpoint = "/api/personas/preferences/me";
  const originalResponse = await page.request.get(endpoint);
  expect(originalResponse.status()).toBe(200);
  const original = await originalResponse.json() as {
    revision: number; active_persona_id: string | null; show_persona_selector: boolean;
  };
  expect(Number.isSafeInteger(original.revision)).toBe(true);
  expect(original.show_persona_selector,
    "The approved persona acceptance principal must permit the selector").toBe(true);

  const catalogResponse = await page.request.get("/api/personas/");
  expect(catalogResponse.status()).toBe(200);
  const catalog = await catalogResponse.json() as Array<{
    id: string; name: string; is_active: boolean;
  }>;
  expect(Array.isArray(catalog)).toBe(true);
  const alternative = catalog.find(persona =>
    persona.is_active === true && typeof persona.id === "string" &&
    persona.id.length > 0 && persona.id !== original.active_persona_id);
  expect(alternative,
    "Approved persona acceptance needs a different active catalog persona").toBeDefined();
  if (!alternative) return;

  let runs = 0;
  page.context().on("request", request => {
    if (request.method() === "POST" && isInferenceRequest(request.url())) runs++;
  });
  await page.goto("/acceptance/copilotkit/" + encodeURIComponent(conversationId));
  const selector = page.getByRole("combobox", { name: "Active Karen persona" });
  await expect(selector).toHaveValue(original.active_persona_id ?? "");

  try {
    // Observe the actual unmocked browser PUT, not only a React state change.
    const written = page.waitForResponse(response =>
      response.request().method() === "PUT" &&
      new URL(response.url()).pathname === endpoint,
      { timeout: 15000 },
    );
    await selector.selectOption(alternative.id);
    const savedResponse = await written;
    expect(savedResponse.status(), "Persona switch must be accepted by canonical CAS").toBe(200);
    const saved = await savedResponse.json() as {
      revision: number; active_persona_id: string | null;
    };
    expect(saved.revision).toBe(original.revision + 1);
    expect(saved.active_persona_id).toBe(alternative.id);
    await expect(selector).toHaveValue(alternative.id);
    await page.reload();
    await expect(page.getByRole("combobox", { name: "Active Karen persona" }))
      .toHaveValue(alternative.id, { timeout: 30000 });
    const persisted = await page.request.get(endpoint);
    expect(persisted.status()).toBe(200);
    const confirmed = await persisted.json() as {
      revision: number; active_persona_id: string | null;
    };
    expect(confirmed.revision).toBe(saved.revision);
    expect(confirmed.active_persona_id).toBe(alternative.id);
    expect(runs, "Persona changes must never start a model").toBe(0);
  } finally {
    // Restore only if this test's own revision is still current. Never
    // overwrite a newer preference written by another window or actor.
    const latest = await page.request.get(endpoint);
    expect(latest.status(), "Persona cleanup requires verified current state").toBe(200);
    const value = await latest.json() as {
      revision: number; active_persona_id: string | null;
    };
    if (value.active_persona_id === alternative.id &&
        value.revision === original.revision + 1) {
      const restored = await page.request.put(endpoint, {
        data: {
          active_persona_id: original.active_persona_id,
          expected_revision: value.revision,
        },
      });
      expect(restored.status(), "Persona restoration must be CAS-confirmed").toBe(200);
      const confirmed = await restored.json() as {
        revision: number; active_persona_id: string | null;
      };
      expect(confirmed.active_persona_id).toBe(original.active_persona_id);
      expect(confirmed.revision).toBe(value.revision + 1);
    } else {
      // A concurrent new writer won. Do not falsely report this test's
      // preference restoration or clobber that newer user's choice.
      expect(value.active_persona_id,
        "Persona changed concurrently: refusing to overwrite the newer selection")
        .toBe(original.active_persona_id);
    }
  }
});

/**
 * Negative-path live cancellation proof only. A fresh absent transport run ID
 * cannot refer to any approved model execution and must not mutate history.
 * This deliberately does NOT prove a real worker was cancelled.
 */
test("CK-07F rejects runless and nonexistent stop requests without changing saved conversation", async ({ page }) => {
  requireApprovedNativeFixture();
  if (!email || !password || !conversationId) return;
  await signInApprovedKaren(page, email, password);

  const threadUrl = "/api/copilotkit/threads/" +
    encodeURIComponent(conversationId) + "/messages";
  const draftUrl = "/api/conversations/" +
    encodeURIComponent(conversationId) + "/draft";
  const stopUrl = "/api/copilotkit/agent/default/stop/" +
    encodeURIComponent(conversationId);
  const beforeThread = await page.request.get(threadUrl);
  const beforeDraft = await page.request.get(draftUrl);
  expect(beforeThread.status(), "Requires an authenticated owned canonical thread").toBe(200);
  expect(beforeDraft.status(), "Requires authenticated canonical draft").toBe(200);
  const history = await beforeThread.json();
  const draft = await beforeDraft.json();

  const forbidden: string[] = [];
  page.context().on("request", request => {
    if (request.method() === "POST" && isInferenceRequest(request.url())) {
      forbidden.push(new URL(request.url()).pathname);
    }
  });

  // Mount the actual native view under the same authenticated principal.
  // The event listener is intentionally scoped to browser-driven requests;
  // APIRequestContext calls below are explicit probes, not UI traffic.
  await page.goto("/acceptance/copilotkit/" + encodeURIComponent(conversationId));
  await expect(page.getByTestId("karen-copilot-controlled-chat")).toBeVisible({
    timeout: 30000,
  });
  expect(forbidden, "Opening native chat must not start inference").toEqual([]);

  // Missing exact run identity is rejected before backend cancellation.
  const runless = await page.request.post(stopUrl, {
    data: { threadId: conversationId },
  });
  expect(runless.status()).toBe(422);
  expect(JSON.stringify(await runless.json())).not.toContain("cancelled");

  // Use a high-entropy absent identifier, not an arbitrary known run.
  // The canonical backend still repeats tenant, user and conversation checks.
  const impossibleId = "ck07_absent_" + crypto.randomUUID().replace(/-/g, "");
  const unknown = await page.request.post(stopUrl, {
    data: { runId: impossibleId },
  });
  expect(unknown.status(), "Absent scoped run must not appear cancellable").toBe(404);
  expect(JSON.stringify(await unknown.json())).not.toContain("cancellation_confirmed");

  const afterThread = await page.request.get(threadUrl);
  const afterDraft = await page.request.get(draftUrl);
  expect(afterThread.status()).toBe(200);
  expect(afterDraft.status()).toBe(200);
  expect(await afterThread.json(), "Rejected stop must not fabricate a history change")
    .toEqual(history);
  expect(await afterDraft.json(), "Rejected stop must not alter any unsent draft")
    .toEqual(draft);
  expect(forbidden, "Invalid stop must never execute inference").toEqual([]);
});

/**
 * Positive cancellation proof is MUTATING and requires a separate disposable,
 * owner-scoped conversation and explicit approval to invoke a real model.
 * It never uses mock AG-UI frames, a synthetic worker or invented receipts.
 * This is single-deployment worker proof, not a cross-worker guarantee.
 */
test("CK-07F3 operator-approved real native stop confirms the durable worker outcome", async ({ page }) => {
  const enabled = process.env.KAREN_COPILOTKIT_LIVE_STOP_REQUIRED === "true";
  test.skip(!enabled, "Real model cancellation requires an approved disposable conversation");
  requireApprovedNativeFixture();
  const dedicatedThread = process.env.KAREN_COPILOTKIT_LIVE_STOP_CONVERSATION_ID;
  if (!dedicatedThread || !UUID.test(dedicatedThread) || dedicatedThread === conversationId) {
    throw new Error("Live Stop requires a distinct valid, disposable owned conversation UUID");
  }
  if (!email || !password) throw new Error("Approved sanitized sign-in required");
  test.setTimeout(retryRequired ? 360000 : 240000);
  if (retryRequired) {
    const deployment = await page.request.get("/api/deployment-revision", { maxRedirects: 0, maxRetries: 0 });
    expect(deployment.status()).toBe(200);
    expect(await deployment.json()).toEqual({ status: "ok", revision: process.env.KAREN_CHAT_BOOT_REVISION });
  }
  await signInApprovedKaren(page, email, password);
  const read = (path: string) => readAuthorizedSameOriginJson(page, path);

  const inferenceRequests: string[] = [];
  const retryMutations: string[] = [];
  if (retryRequired) page.context().on("request", request => {
    const pathname = new URL(request.url()).pathname;
    if (request.method() !== "POST") return;
    if (isInferenceRequest(request.url())) inferenceRequests.push(pathname);
    if (pathname.startsWith("/api/copilotkit/agent/default/draft-retry/")) retryMutations.push(pathname);
  });

  const capabilities = await read("/api/chat/ag-ui/capabilities");
  expect(capabilities.status).toBe(200);
  const flags = capabilities.body as {
    enabled: boolean; governed_history: boolean; attachment_draft_submission?: boolean;
  };
  expect(flags.enabled, "Real execution must use enabled canonical AG-UI").toBe(true);
  expect(flags.governed_history, "Positive stop needs durable run admission").toBe(true);
  const refs: Array<{ source_id: string; revision: string }> = [];
  if (retryAttachment) {
    expect(flags.attachment_draft_submission, "Attachment proof must not silently fall back to text").toBe(true);
    const source = process.env.KAREN_KEXP_RETRY_SOURCE_ID;
    const revision = process.env.KAREN_KEXP_RETRY_SOURCE_REVISION;
    if (!source || !UUID.test(source) || source !== source.toLowerCase() ||
        !revision || !/^[a-f0-9]{64}$/.test(revision)) {
      throw new Error("Attachment proof requires a reviewed existing sanitized owned source and exact revision");
    }
    refs.push({ source_id: source, revision });
  }

  const prefix = "/api/copilotkit/threads/" + encodeURIComponent(dedicatedThread);
  const before = await read(prefix + "/messages");
  expect(before.status).toBe(200);
  const original = before.body as {
    threadId: string; messages: Array<{ id: string; role: string; content: string }>;
  };
  expect(original.threadId).toBe(dedicatedThread);
  expect(original.messages, "Live Stop uses an empty disposable conversation").toEqual([]);
  const draftUrl = "/api/conversations/" + encodeURIComponent(dedicatedThread) + "/draft";
  const draftReadUrl = retryRequired ? draftUrl + "?include_attachments=true" : draftUrl;
  const draft = await read(draftReadUrl);
  expect(draft.status).toBe(200);
  const initialDraft = draft.body as {
    text: string; revision: number; attachment_references: Array<{ source_id: string; revision: string }>;
  };
  expect(initialDraft.text, "Disposable conversation must have no unsent text").toBe("");
  if (retryRequired) expect(initialDraft.attachment_references).toEqual([]);
  if (retryAttachment) {
    // The standalone native preview has no file picker. Seed only a reviewed
    // reference through the genuine owner-scoped CAS; do not create or mock
    // an artifact. This is attachment recovery, not file-picker proof.
    expect(Number.isSafeInteger(initialDraft.revision)).toBe(true);
    const seeded = await seedApprovedAcceptanceDraft(page, draftUrl, {
      text: "", expected_revision: initialDraft.revision, attachment_references: refs,
    });
    expect(seeded.status).toBe(200);
    expect(seeded.body).toMatchObject({
      text: "", revision: initialDraft.revision + 1, attachment_references: refs,
    });
  }

  await page.goto("/acceptance/copilotkit/" + encodeURIComponent(dedicatedThread));
  const native = page.getByTestId("karen-copilot-controlled-chat");
  await expect(native).toBeVisible({ timeout: 30000 });
  // Voice buttons and failed-message controls are siblings, not inference
  // controls. Only interact with the uniquely scoped SDK composer.
  const sdkChat = native.getByTestId("karen-copilot-sdk-chat");
  await expect(sdkChat).toBeVisible();
  const composer = sdkChat.locator("textarea");
  await expect(composer, "Native SDK must expose exactly one composer").toHaveCount(1);
  const prompt = "CK-07F3 approved disposable model cancellation: explain a detailed multi-stage thought experiment about sorting 100000 numbered tiles.";
  const attachmentRegion = native.getByRole("region", { name: "Draft attachments" });
  if (retryAttachment) {
    await expect(attachmentRegion).toBeVisible();
    await expect(attachmentRegion).toContainText("References saved");
    await expect(attachmentRegion.getByRole("button", { name: "Remove file reference " + refs[0].source_id })).toBeVisible();
  }
  await composer.fill(prompt);
  await expect.poll(async () => {
    const value = await read(draftReadUrl);
    expect(value.status).toBe(200);
    return (value.body as { text: string }).text;
  }, { timeout: 20000 }).toBe(prompt);

  // Observe the real SDK transport POST. Never log prompt, cookies or streamed
  // model output, and do not supply a fabricated AG-UI runId.
  const submitted = page.waitForRequest(request =>
    request.method() === "POST" &&
    new URL(request.url()).pathname === "/api/copilotkit/agent/default/run",
    { timeout: 30000 },
  );
  await composer.press("Enter");
  const runRequest = await submitted;
  const payload = runRequest.postDataJSON() as {
    threadId: string; runId: string; messages?: Array<{ id: string; role: string }>;
    forwardedProps?: { attachment_references?: unknown };
  };
  expect(payload.threadId).toBe(dedicatedThread);
  if (retryAttachment) expect(payload.forwardedProps?.attachment_references).toEqual(refs);
  expect(RUN_ID.test(payload.runId), "Observe a real SDK-issued run identity").toBe(true);

  // A client transport packet alone does not establish that Karen admitted
  // this run. Require a separate owner-scoped PostgreSQL-backed status GET
  // to see the exact SDK run ID in the canonical running state before Stop.
  const runStatusUrl = "/api/copilotkit/agent/default/runs/" +
    dedicatedThread + "/" + payload.runId + "/status";
  await expect.poll(async () => {
    const status = await read(runStatusUrl);
    if (status.status === 404) return "not-admitted";
    expect(status.status, "Canonical run status must be readable").toBe(200);
    const body = status.body as {
      status: string; cancel_requested: boolean; cancellation_confirmed: boolean;
    };
    expect(body.cancel_requested).toBe(false);
    expect(body.cancellation_confirmed).toBe(false);
    return body.status;
  }, { timeout: 15000, intervals: [100, 200, 300, 500] }).toBe("running");

  // If the model finishes before Stop is available, this test fails rather
  // than interpreting a completed run as successful cancellation.
  // Never click Stop dictation or any other similarly named sibling.
  // An ambiguous SDK Stop is a test failure, never an arbitrary first match.
  const stop = sdkChat.getByRole("button", { name: /stop/i });
  await expect(stop, "Require one and only one SDK inference Stop").toHaveCount(1, {
    timeout: 20000,
  });
  await expect(stop).toBeVisible();
  await expect(stop).toBeEnabled();
  const stopUrl = "/api/copilotkit/agent/default/stop/" + dedicatedThread;
  const outboundStops: string[] = [];
  page.on("request", request => {
    if (request.method() === "POST" &&
        new URL(request.url()).pathname === stopUrl) {
      outboundStops.push(request.postData() ?? "");
    }
  });
  const stopReceipt = page.waitForResponse(response =>
    response.request().method() === "POST" &&
    new URL(response.url()).pathname === stopUrl,
    { timeout: 20000 },
  );
  await stop.click();
  const response = await stopReceipt;
  expect(outboundStops, "Native Stop must target exactly one observed run")
    .toEqual([JSON.stringify({ runId: payload.runId })]);
  expect([200, 202], "Stop must be accepted by the canonical owned-run gateway")
    .toContain(response.status());
  const receipt = await response.json() as {
    status: string; cancel_requested: boolean; cancellation_confirmed: boolean;
  };
  expect(receipt.cancel_requested).toBe(true);
  expect(["cancelling", "cancelled"]).toContain(receipt.status);
  expect(receipt.cancellation_confirmed).toBe(receipt.status === "cancelled");

  if (!receipt.cancellation_confirmed) {
    await expect(native.getByTestId("karen-copilot-stop-status"))
      .toContainText("confirmation is still pending");
    await expect.poll(async () => {
      const check = native.getByRole("button", { name: "Check cancellation status" });
      if (await check.isVisible()) {
        await expect(check).toBeEnabled();
        await check.click();
      }
      return (await native.getByTestId("karen-copilot-stop-status").textContent()) ?? "";
    }, { timeout: 100000, intervals: [1500, 2000, 3000] })
      .toContain("Karen confirmed this run was cancelled.");
  }

  // Even an immediate 200 stop must be reflected in the actual native
  // UI, not only in a server JSON payload.
  await expect(native.getByTestId("karen-copilot-stop-status"))
    .toContainText("Karen confirmed this run was cancelled.");
  const terminal = await read(runStatusUrl);
  expect(terminal.status, "Read-only canonical run status must be available").toBe(200);
  expect(terminal.body).toEqual({
    status: "cancelled", cancel_requested: true, cancellation_confirmed: true,
  });
  const stored = await read(prefix + "/messages");
  expect(stored.status).toBe(200);
  const persisted = stored.body as {
    threadId: string; messages: Array<{ id: string; role: string; content: string }>;
  };
  expect(persisted.threadId).toBe(dedicatedThread);
  expect(persisted.messages.filter(m => m.role === "assistant"),
    "Cancelled run must not create a falsely completed assistant transcript")
    .toEqual([]);
  if (retryRequired) {
    // This is a real ledger-bound submission, not a generated test identity.
    const submissionId = payload.messages?.filter(message => message.role === "user").at(-1)?.id;
    const identity = submissionId?.match(retryAttachment
      ? /^draft-v2-([1-9][0-9]{0,15})-([a-f0-9]{64})$/
      : /^draft-v1-([1-9][0-9]{0,15})$/);
    if (!submissionId || !identity) throw new Error("Missing exact governed original submission identity");
    if (retryAttachment) {
      const expectedDigest = createHash("sha256").update(JSON.stringify(refs.map(
        ({ revision, source_id }) => ({ revision, source_id }),
      )), "utf8").digest("hex");
      expect(identity[2]).toBe(expectedDigest);
    }
    const revision = Number(identity[1]);
    expect(Number.isSafeInteger(revision) && revision < Number.MAX_SAFE_INTEGER - 1).toBe(true);
    const readDraft = async () => {
      const result = await read(draftReadUrl);
      expect(result.status).toBe(200);
      return result.body as {
        text: string; revision: number;
        attachment_references: Array<{ source_id: string; revision: string }>;
      };
    };
    const retained = { text: prompt, revision, attachment_references: refs };
    await expect.poll(readDraft, { timeout: 20000 }).toMatchObject(retained);
    const statusPath = "/api/copilotkit/agent/default/submissions/" +
      dedicatedThread + "/" + submissionId + "/status";
    const statusReceipt = await read(statusPath);
    expect(statusReceipt.status).toBe(200);
    expect(statusReceipt.body).toMatchObject({
      runId: payload.runId, submissionId, status: "cancelled",
      cancel_requested: true, cancellation_confirmed: true,
    });
    const retryPath = "/api/copilotkit/agent/default/draft-retry/" +
      dedicatedThread + "/" + submissionId;
    const eligible = await read(retryPath);
    expect(eligible.status).toBe(200);
    expect(eligible.body).toEqual({
      submission_id: submissionId, eligible: true,
      prepared_revision: null, prepared_current: false,
    });

    // Reload removes transient component holds. Recover through the actual
    // saved draft and owner-scoped ledger; no second run may be started.
    await page.reload();
    await expect(native).toBeVisible({ timeout: 30000 });
    await expect(composer).toHaveValue(prompt);
    const discover = native.getByRole("button", { name: "Check saved draft recovery", exact: true });
    await expect(discover).toBeEnabled();
    await discover.click();
    const check = native.getByRole("button", { name: "Check run status and saved history", exact: true });
    await expect(check).toBeEnabled();
    await check.click();
    const prepare = native.getByRole("button", { name: "Prepare failed draft for retry", exact: true });
    await expect(prepare).toBeEnabled({ timeout: 30000 });
    expect(retryMutations).toEqual([]);
    expect(inferenceRequests).toEqual(["/api/copilotkit/agent/default/run"]);
    expect(await readDraft()).toMatchObject(retained);
    if (retryLostResponse) {
      // Fault injection at one exact same-origin browser response boundary.
      // Forward the authentic POST once; never fulfill a synthetic receipt,
      // replay the mutation, follow redirects or intercept other endpoints.
      const origin = new URL(page.url()).origin;
      const target = origin + retryPath;
      const receipts: Array<{ status: number; body: unknown }> = [];
      let forwarded = 0;
      const handler = async (route: Route) => {
        if (route.request().method() !== "POST") {
          await route.fallback();
          return;
        }
        forwarded += 1;
        try {
          if (forwarded !== 1 || route.request().url() !== target) {
            throw new Error("Unexpected retry mutation replay or destination");
          }
          const upstream = await route.fetch({ maxRedirects: 0, maxRetries: 0, timeout: 30000 });
          try {
            receipts.push({ status: upstream.status(), body: await upstream.json() });
          } finally {
            await upstream.dispose();
          }
        } finally {
          // Drop only the delivery of the real mutation's response.
          await route.abort("failed");
        }
      };
      await page.route(target, handler);
      try {
        await prepare.click();
        await expect.poll(() => receipts.length, { timeout: 30000 }).toBe(1);
        expect(receipts[0]).toEqual({
          status: 200, body: { submission_id: submissionId, revision: revision + 1 },
        });
        await expect(native).toContainText("Retry preparation could not be verified. Sending remains blocked.");
        expect(await readDraft()).toMatchObject({ ...retained, revision: revision + 1 });
        // The UI must remain blocked until the user explicitly checks the
        // original durable receipt and successor readback.
        await expect(prepare).toHaveCount(0);
        expect(inferenceRequests).toEqual(["/api/copilotkit/agent/default/run"]);
        await expect(check).toBeEnabled();
        await check.click();
        await expect(native).toContainText(
          "Retry preparation was recovered and verified. Review the draft and select Send when ready.",
        );
        expect(forwarded).toBe(1);
      } finally {
        await page.unroute(target, handler);
      }
    } else {
      const preparedResponse = page.waitForResponse(response =>
        response.request().method() === "POST" && new URL(response.url()).pathname === retryPath,
        { timeout: 30000 });
      await prepare.click();
      const prepared = await preparedResponse;
      expect(prepared.status()).toBe(200);
      expect(await prepared.json()).toEqual({ submission_id: submissionId, revision: revision + 1 });
      await expect(native).toContainText("Draft prepared and verified. Review it and select Send when ready.");
    }
    await expect(composer).toHaveValue(prompt);
    expect(await readDraft()).toMatchObject({ ...retained, revision: revision + 1 });
    const causal = await read(retryPath);
    expect(causal.status).toBe(200);
    expect(causal.body).toEqual({
      submission_id: submissionId, eligible: false,
      prepared_revision: revision + 1, prepared_current: true,
    });
    await page.reload();
    await expect(composer).toHaveValue(prompt, { timeout: 30000 });
    if (retryAttachment) {
      await expect(attachmentRegion).toContainText("References saved");
      await expect(attachmentRegion.getByRole("button", { name: "Remove file reference " + refs[0].source_id })).toBeVisible();
    }
    expect(await readDraft()).toMatchObject({ ...retained, revision: revision + 1 });
    expect(inferenceRequests).toEqual(["/api/copilotkit/agent/default/run"]);
    expect(retryMutations).toEqual([retryPath]);
    const after = await read(prefix + "/messages");
    expect(after.status).toBe(200);
    expect(after.body).toMatchObject({ threadId: dedicatedThread, messages: persisted.messages });
    // No successor execution or cleanup; preserve actual evidence.
  }
  // The disposable conversation is intentionally retained as audit evidence.
  // No user-facing fixture or production message is ever deleted as cleanup.
});

/**
 * Read-only consumer-adapter proof using the same approved owned conversation.
 * The SessionProvider is real; never replace it with a browser-owned thread.
 * No provider selection, session creation, or model execution is performed.
 */
test("CK-CONSUMER-01 gated consumer preview restores an owned session without inference", async ({ page }) => {
  requireApprovedNativeFixture();
  if (!email || !password || !conversationId) return;
  await signInApprovedKaren(page, email, password);

  const owned = await page.request.get(
    "/api/conversations/" + encodeURIComponent(conversationId),
  );
  expect(owned.status(), "Consumer preview requires an owned canonical conversation").toBe(200);

  // Derive expected speaker identity independently from the authenticated
  // backend, never from the rendered text or untrusted browser storage.
  const currentIdentity = await page.request.get("/api/auth/me");
  expect(currentIdentity.status(), "Canonical authenticated identity must be available").toBe(200);
  const account: unknown = await currentIdentity.json();
  expect(account && typeof account === "object" && !Array.isArray(account)).toBe(true);
  const auth = account as Record<string, unknown>;
  // /api/auth/me is owner-authenticated and response_model=UserResponse
  // deliberately excludes a redundant "authenticated" flag.
  expect(typeof auth.user_id).toBe("string");
  expect(UUID.test(auth.user_id as string)).toBe(true);
  expect(typeof auth.tenant_id).toBe("string");
  expect(UUID.test(auth.tenant_id as string)).toBe(true);
  const normalizedName =
    typeof auth.full_name === "string" ? auth.full_name.trim().replace(/\s+/g, " ") : "";
  const expectedUserSpeaker = normalizedName.length > 0 && normalizedName.length <= 100
    ? normalizedName : "You";

  // Require authentic owner-scoped user AND assistant turns for visible
  // speaker acceptance. Never manufacture an SDK transcript in Playwright.
  const savedMessages = await page.request.get(
    "/api/copilotkit/threads/" + encodeURIComponent(conversationId) + "/messages",
  );
  expect(savedMessages.status(),
    "Speaker acceptance needs authenticated persisted user/assistant history").toBe(200);
  const speakerHistory = await savedMessages.json() as {
    threadId: string;
    messages: Array<{ id: string; role: string }>;
  };
  expect(speakerHistory.threadId).toBe(conversationId);
  expect(speakerHistory.messages.some(message => message.role === "user"),
    "Owned fixture must contain a real user turn").toBe(true);
  expect(speakerHistory.messages.some(message => message.role === "assistant"),
    "Owned fixture must contain a real assistant turn").toBe(true);

  const inferred: string[] = [];
  page.context().on("request", request => {
    if (request.method() === "POST" && isInferenceRequest(request.url())) {
      inferred.push(new URL(request.url()).pathname);
    }
  });

  const previewPath = "/acceptance/copilotkit-consumer/" + encodeURIComponent(conversationId);
  await page.goto(previewPath);
  await expect(page.getByTestId("karen-copilot-consumer-acceptance")).toBeVisible();
  await expect(page.getByTestId("karen-copilot-consumer-chat")).toBeVisible({
    timeout: 30000,
  });
  await expect(page.getByTestId("karen-copilot-consumer-chat"))
    .toHaveAttribute("data-conversation-id", conversationId);
  await expect(page.getByTestId("karen-copilot-sdk-chat")).toBeVisible({
    timeout: 30000,
  });
  const userSpeaker = page.getByTestId("karen-copilot-user-speaker").last();
  const karenSpeaker = page.getByTestId("karen-copilot-assistant-speaker").last();
  await expect(userSpeaker, "Saved user messages must identify their speaker")
    .toBeVisible({ timeout: 30000 });
  await expect(userSpeaker).toHaveText(expectedUserSpeaker);
  await expect(userSpeaker).toHaveAttribute("aria-label", `User: ${expectedUserSpeaker}`);
  const userSpeakerTexts = await page.getByTestId("karen-copilot-user-speaker")
    .allTextContents();
  expect(userSpeakerTexts.length).toBeGreaterThan(0);
  expect(userSpeakerTexts.every(label => label === expectedUserSpeaker),
    "Every saved user turn must carry the canonical authenticated display name").toBe(true);
  await expect(karenSpeaker, "Saved assistant messages must visibly identify Karen")
    .toBeVisible({ timeout: 30000 });
  await expect(karenSpeaker).toHaveText("Karen");
  await expect(karenSpeaker).toHaveAttribute("aria-label", "Assistant: Karen");
  await page.setViewportSize({ width: 1440, height: 900 });
  const desktopContext = page.getByTestId("karen-copilot-response-context");
  const showContext = desktopContext.getByRole("button", { name: "Show response context" });
  const intelligence = desktopContext.locator(
    '[data-testid="conversation-context-rail"], [data-testid="karen-copilot-rail-unverified"]',
  );
  await expect(showContext).toBeVisible();
  await expect(showContext).toHaveAttribute("aria-expanded", "false");
  await expect(intelligence).toHaveCount(0);
  await showContext.click();
  const hideContext = desktopContext.getByRole("button", { name: "Hide response context" });
  await expect(hideContext).toHaveAttribute("aria-expanded", "true");
  await expect(intelligence, "The expanded CopilotKit desktop must render exactly one canonical intelligence rail")
    .toHaveCount(1);
  await expect(intelligence).toBeVisible();
  await hideContext.click();
  await expect(intelligence).toHaveCount(0);
  await expect(showContext).toHaveAttribute("aria-expanded", "false");
  await expect(page.getByTestId("karen-copilot-model-discovery")).toBeVisible();
  await expect(page.getByRole("button", { name: "Find conversations" })).toBeEnabled();
  await expect(page.getByRole("button", { name: "New conversation" })).toBeEnabled();
  expect(inferred, "Opening a saved consumer thread must not start inference").toEqual([]);

  await page.getByRole("button", { name: "Find conversations" }).click();
  await expect(page.getByRole("searchbox", { name: "Find a conversation" })).toBeVisible();
  await page.getByRole("button", { name: "Find conversations" }).click();
  await expect(page.getByRole("searchbox", { name: "Find a conversation" })).toHaveCount(0);
  expect(inferred, "History navigation must be read-only").toEqual([]);

  await page.reload();
  await expect(page.getByTestId("karen-copilot-consumer-chat")).toBeVisible({
    timeout: 30000,
  });
  await expect(page.getByTestId("karen-copilot-consumer-chat"))
    .toHaveAttribute("data-conversation-id", conversationId);
  await expect(page.getByTestId("karen-copilot-sdk-chat")).toBeVisible();
  // Recovery must retain the same speaker boundary without a new model run.
  const restoredUserSpeakers = page.getByTestId("karen-copilot-user-speaker");
  await expect(restoredUserSpeakers.last())
    .toBeVisible({ timeout: 30000 });
  await expect(restoredUserSpeakers.last()).toHaveText(expectedUserSpeaker);
  await expect(restoredUserSpeakers.last())
    .toHaveAttribute("aria-label", `User: ${expectedUserSpeaker}`);
  const restoredNames = await restoredUserSpeakers.allTextContents();
  expect(restoredNames.length).toBeGreaterThan(0);
  expect(restoredNames.every(label => label === expectedUserSpeaker),
    "Reload must retain the authenticated speaker for every saved user turn").toBe(true);
  const restoredKarenSpeakers = page.getByTestId("karen-copilot-assistant-speaker");
  await expect(restoredKarenSpeakers.last()).toHaveText("Karen", { timeout: 30000 });
  await expect(restoredKarenSpeakers.last())
    .toHaveAttribute("aria-label", "Assistant: Karen");
  expect(inferred, "Consumer reload must not create a model run").toEqual([]);

  await page.goto("/dashboard");
  // The live dashboard already mounts KarenCopilotConsumerChat; do not
  // accidentally attest the retired assistant-ui renderer instead.
  await expect(page.getByTestId("karen-copilot-consumer-chat"))
    .toBeVisible({ timeout: 30000 });
  expect(inferred, "Ordinary dashboard navigation must not start inference").toEqual([]);
});

test("CK-CONSUMER-02 unavailable scoped conversation cannot become a new thread", async ({ page }) => {
  requireApprovedNativeFixture();
  if (!email || !password || !conversationId) return;
  await signInApprovedKaren(page, email, password);

  // A fresh random UUID is not an existing owned conversation; fail if it
  // happens to exist rather than altering any consumer's transcript.
  const absentId = crypto.randomUUID();
  const existing = await page.request.get("/api/conversations/" + absentId);
  expect(existing.status(), "Fixture must be an absent canonical conversation").toBe(404);

  const forbidden: string[] = [];
  page.context().on("request", request => {
    if (request.method() !== "POST") return;
    const path = new URL(request.url()).pathname;
    if (isInferenceRequest(request.url()) ||
        path.startsWith("/api/conversations/ensure-session/")) {
      forbidden.push(path);
    }
  });

  await page.goto("/acceptance/copilotkit-consumer/" + absentId);
  await expect(page.getByTestId("karen-copilot-consumer-acceptance")).toBeVisible();
  await expect(page.getByText("The requested conversation could not be verified. No replacement conversation was created."))
    .toBeVisible({ timeout: 30000 });
  await expect(page.getByTestId("karen-copilot-consumer-chat")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "New conversation" })).toHaveCount(0);
  expect(forbidden, "Failed strict load cannot create a replacement or execute inference")
    .toEqual([]);
});


// Explicit opt-in only; the fixture must be a dedicated disposable conversation.
// Never rate an existing customer answer or run this as part of read-only acceptance.
test("CK-FEEDBACK-01 authenticated rating persists across reload and clears", async ({ page }) => {
  const enabled = process.env.KAREN_COPILOTKIT_FEEDBACK_ACCEPTANCE_REQUIRED === "true";
  test.skip(!enabled, "Requires explicit disposable feedback acceptance");
  const fixture = process.env.KAREN_FEEDBACK_CONVERSATION_ID;
  if (!email || !password || !fixture || !UUID.test(fixture) || fixture === conversationId) {
    throw new Error("Feedback acceptance requires credentials and a distinct disposable conversation");
  }
  await signInApprovedKaren(page, email, password);
  const historyUrl = "/api/copilotkit/threads/" + encodeURIComponent(fixture) + "/messages";
  const readHistory = async () => {
    const response = await page.request.get(historyUrl);
    expect(response.status()).toBe(200);
    const history = await response.json() as {
      threadId: string; messages: Array<{ id: string; role: string; content: string }>;
    };
    expect(history.threadId).toBe(fixture);
    expect(Array.isArray(history.messages)).toBe(true);
    return history;
  };
  const original = await readHistory();
  const assistants = original.messages.filter(message => message.role === "assistant");
  expect(assistants.length, "Disposable fixture must have exactly one assistant response").toBe(1);
  const messageId = assistants[0].id;
  expect(UUID.test(messageId)).toBe(true);
  const target = "/api/chat/ag-ui/feedback/" + encodeURIComponent(fixture) + "/" + encodeURIComponent(messageId);
  const readRating = async () => {
    const response = await page.request.get(target);
    expect(response.status()).toBe(200);
    const state = await response.json() as {
      schema_version: number; conversation_id: string; assistant_message_id: string;
      rating: string | null; revision: number;
    };
    expect(state.schema_version).toBe(1);
    expect(state.conversation_id === fixture && state.assistant_message_id === messageId).toBe(true);
    expect(Number.isSafeInteger(state.revision) && state.revision >= 0).toBe(true);
    return state;
  };
  const initial = await readRating();
  expect(initial.rating, "Only an unrated disposable response may be modified").toBeNull();
  expect(initial.revision).toBeLessThan(Number.MAX_SAFE_INTEGER - 1);
  let inference = 0;
  let writes = 0;
  page.context().on("request", request => {
    if (request.method() !== "POST") return;
    if (isInferenceRequest(request.url())) inference++;
    if (new URL(request.url()).pathname === "/api/chat/ag-ui/feedback/mutations") writes++;
  });
  await page.goto("/acceptance/copilotkit-consumer/" + encodeURIComponent(fixture));
  const chat = page.getByTestId("karen-copilot-consumer-chat");
  await expect(chat).toHaveAttribute("data-conversation-id", fixture);
  const assistant = chat.getByTestId("karen-copilot-assistant-message");
  await expect(assistant).toHaveCount(1);
  await expect(assistant.getByTestId("karen-restored-execution-receipt")).toBeVisible();
  const feedback = assistant.getByRole("group", { name: "Response feedback" });
  const helpful = feedback.getByRole("button", { name: "Helpful", exact: true });
  const unhelpful = feedback.getByRole("button", { name: "Not helpful", exact: true });
  await expect(helpful).toHaveAttribute("aria-pressed", "false");
  await expect(unhelpful).toHaveAttribute("aria-pressed", "false");
  await expect(helpful).toHaveAttribute("aria-disabled", "false");
  const mutate = async (rating: "helpful" | null, revision: number) => {
    const responsePromise = page.waitForResponse(response =>
      new URL(response.url()).pathname === "/api/chat/ag-ui/feedback/mutations" &&
      response.request().method() === "POST");
    await helpful.focus();
    await helpful.press("Space");
    const response = await responsePromise;
    expect(response.status()).toBe(200);
    const body = response.request().postDataJSON();
    expect(body.conversation_id === fixture && body.assistant_message_id === messageId).toBe(true);
    expect(body.rating).toBe(rating);
    expect(body.expected_revision).toBe(revision);
    expect(UUID.test(body.idempotency_key)).toBe(true);
    const receipt = await response.json();
    expect(receipt.committed).toBe(true);
    expect(receipt.receipt.idempotency_key === body.idempotency_key).toBe(true);
    expect(receipt.receipt.revision).toBe(revision + 1);
    await expect(assistant.getByText("Feedback saved.", { exact: true })).toBeVisible();
    await expect(helpful).toBeFocused();
    await expect(helpful).toHaveAttribute("aria-pressed", String(rating === "helpful"));
    const state = await readRating();
    expect(state.rating).toBe(rating);
    expect(state.revision).toBe(revision + 1);
  };
  await mutate("helpful", initial.revision);
  await page.reload();
  await expect(chat).toHaveAttribute("data-conversation-id", fixture);
  await expect(helpful).toHaveAttribute("aria-pressed", "true");
  await expect(helpful).toHaveAttribute("aria-disabled", "false");
  expect((await readRating()).revision).toBe(initial.revision + 1);
  await mutate(null, initial.revision + 1);
  await page.reload();
  await expect(helpful).toHaveAttribute("aria-pressed", "false");
  await expect(unhelpful).toHaveAttribute("aria-pressed", "false");
  const cleared = await readRating();
  expect(cleared.rating).toBeNull();
  expect(cleared.revision).toBe(initial.revision + 2);
  // Compare privately: failed assertions must not print transcript content.
  expect(JSON.stringify(await readHistory()) === JSON.stringify(original),
    "Canonical history must remain unchanged by feedback").toBe(true);
  expect(inference).toBe(0);
  expect(writes).toBe(2);
});
