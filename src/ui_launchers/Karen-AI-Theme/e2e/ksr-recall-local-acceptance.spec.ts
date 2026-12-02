import { expect, test, type Locator, type Page } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { readAuthorizedSameOriginJson, signInApprovedKaren } from "./fixtures/approved-karen-login";

// Enters local credentials and inspects real conversation history: disable all recordings.
test.use({ headless: true, trace: "off", screenshot: "off", video: "off" });

const enabled =
  process.env.KAREN_LOCAL_RECALL_ACCEPTANCE === "1" &&
  process.env.KAREN_LOCAL_CHAT_ACCEPTANCE === "1";

async function ensureConsumerChatVisible(page: Page): Promise<Locator> {
  const askButton = page.getByRole("button", { name: "Ask Karen", exact: true });
  if (await askButton.isVisible({ timeout: 3000 }).catch(() => false)) {
    await askButton.click();
  }
  const chat = page.getByTestId("karen-copilot-consumer-chat");
  await expect(chat).toBeVisible({ timeout: 30_000 });
  return chat;
}

async function cleanupTempState(
  page: Page,
  approvedOrigin: string,
  collectionId: string | null,
  restoreConversationId: string | null,
): Promise<void> {
  if (!collectionId && !restoreConversationId) return;
  await page
    .evaluate(
      async ({ origin, colId, convId }) => {
        if (window.location.origin !== origin) return;
        const token = window.localStorage.getItem("access_token");
        const headers: Record<string, string> = {
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        };
        if (colId) {
          await window.fetch(`/api/conversations/collections/${encodeURIComponent(colId)}`, {
            method: "DELETE",
            credentials: "same-origin",
            headers,
          });
        }
        if (convId) {
          await window.fetch(`/api/conversations/${encodeURIComponent(convId)}`, {
            method: "PUT",
            credentials: "same-origin",
            headers: { ...headers, "Content-Type": "application/json" },
            body: JSON.stringify({ is_active: true }),
          });
        }
      },
      { origin: approvedOrigin, colId: collectionId, convId: restoreConversationId },
    )
    .catch(() => {});
}

test("KSR local consumer Recall end-to-end acceptance (pagination, exact/hybrid search, collections, suggestions, archive, and read-only resume)", async ({
  page,
}) => {
  test.setTimeout(180_000);
  test.skip(
    !enabled,
    "Runs only when KAREN_LOCAL_RECALL_ACCEPTANCE=1 and KAREN_LOCAL_CHAT_ACCEPTANCE=1 are set.",
  );

  const email = process.env.KAREN_UX_EMAIL;
  const password = process.env.KAREN_UX_PASSWORD;
  const configuredUrl = process.env.KAREN_BASE_URL;
  if (!email || !password || !configuredUrl) {
    throw new Error("KAREN_BASE_URL, KAREN_UX_EMAIL, and KAREN_UX_PASSWORD are required.");
  }
  const approvedOrigin = new URL(configuredUrl).origin;

  const pageErrors: string[] = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));

  const executionPosts: string[] = [];
  page.on("request", (req) => {
    if (req.method() === "POST") {
      const pathname = new URL(req.url()).pathname;
      if (
        pathname.startsWith("/api/copilotkit") ||
        pathname.startsWith("/api/chat") ||
        pathname.startsWith("/api/automation")
      ) {
        executionPosts.push(pathname);
      }
    }
  });

  await signInApprovedKaren(page, email, password, { allowLocalLoopback: true });
  let chat = await ensureConsumerChatVisible(page);
  await expect(chat.getByRole("button", { name: "Find conversations" })).toBeEnabled({
    timeout: 30_000,
  });

  let createdCollectionId: string | null = null;
  let archivedConversationId: string | null = null;

  try {
    // 1. Pagination (#10) + recent grouping
    await chat.getByRole("button", { name: "Find conversations" }).click();
    const historyPanel = page.locator("#karen-copilot-history");
    await expect(historyPanel).toBeVisible();
    await expect(historyPanel.getByText(/Showing \d+ of \d+ conversations/)).toBeVisible();

    const matchingGroup = historyPanel.getByRole("group", { name: "Matching conversations" });
    const initialCount = await matchingGroup.locator("button[data-conversation-id]").count();
    expect(initialCount).toBeGreaterThanOrEqual(20);

    const loadMoreBtn = historyPanel.getByRole("button", { name: "Load more conversations" });
    await expect(loadMoreBtn).toBeVisible();
    const page2RespPromise = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === "/api/conversations" &&
        res.url().includes("before_updated_at=") &&
        res.url().includes("before_conversation_id=") &&
        res.request().method() === "GET",
    );
    await loadMoreBtn.click();
    const page2Resp = await page2RespPromise;
    expect(page2Resp.status()).toBe(200);

    const afterMoreIds = await matchingGroup
      .locator("button[data-conversation-id]")
      .evaluateAll((els) => els.map((el) => el.getAttribute("data-conversation-id") || ""));
    expect(afterMoreIds.length).toBeGreaterThan(initialCount);
    expect(new Set(afterMoreIds).size).toBe(afterMoreIds.length);

    // 2. Exact search (#11, #12) + canonical open
    const searchBox = historyPanel.getByRole("searchbox", { name: "Find a conversation" });
    await searchBox.fill("stopwatch");
    const exactRespPromise = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === "/api/conversations/search" &&
        res.request().method() === "POST",
    );
    await historyPanel.getByRole("button", { name: "Search", exact: true }).click();
    const exactResp = await exactRespPromise;
    expect(exactResp.status()).toBe(200);
    expect(exactResp.headers()["cache-control"] || "").toContain("no-store");

    const firstHit = matchingGroup.locator("button[data-conversation-id]").first();
    await expect(firstHit).toBeVisible();
    const targetConvId = await firstHit.getAttribute("data-conversation-id");
    expect(targetConvId).toBeTruthy();
    await firstHit.click();
    await expect(chat).toHaveAttribute("data-conversation-id", targetConvId!, {
      timeout: 30_000,
    });

    // 3. Smart hybrid search + archived toggle + clean ts_headline excerpt (#11, #13, #19)
    await chat.getByRole("button", { name: "Find conversations" }).click();
    await expect(historyPanel).toBeVisible();
    await historyPanel.getByRole("button", { name: "Smart hybrid" }).click();
    await historyPanel.getByRole("checkbox", { name: "Include archived" }).click();
    await searchBox.fill("time plugin");
    const hybridRespPromise = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === "/api/conversations/search/hybrid" &&
        res.request().method() === "POST",
    );
    await historyPanel.getByRole("button", { name: "Search", exact: true }).click();
    const hybridResp = await hybridRespPromise;
    expect(hybridResp.status()).toBe(200);
    expect(hybridResp.headers()["cache-control"] || "").toContain("no-store");
    await expect(historyPanel.getByText(/Hybrid search: exact \+ full-text/)).toBeVisible();
    const hybridBody = await hybridResp.json() as { hits: Array<{ excerpt: string }> };
    expect(hybridBody.hits.length).toBeGreaterThan(0);
    for (const hit of hybridBody.hits) {
      expect(hit.excerpt).not.toContain(",time,");
      expect(hit.excerpt).not.toContain(",plugin,");
    }

    // 4. Suggested groups (non-authoritative) vs Saved collections + reload persistence (#16, #24)
    await searchBox.fill("");
    const sugRespPromise = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === "/api/conversations/organization/suggestions" &&
        res.request().method() === "GET",
    );
    await historyPanel.getByRole("tab", { name: "Suggested groups" }).click();
    const sugResp = await sugRespPromise;
    expect(sugResp.status()).toBe(200);
    expect(sugResp.headers()["cache-control"] || "").toContain("no-store");
    await expect(historyPanel.getByText(/Suggested groups \(not saved\)/)).toBeVisible();
    const sugBody = await sugResp.json() as {
      groups: Array<{ persisted: boolean; authority: string; suggested_name: string }>;
    };
    expect(sugBody.groups.length).toBeGreaterThan(0);
    expect(sugBody.groups.every((g) => g.authority === "suggested" && g.persisted === false)).toBe(
      true,
    );

    const colsListPromise1 = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === "/api/conversations/collections" &&
        res.request().method() === "GET",
    );
    await historyPanel.getByRole("tab", { name: "Collections" }).click();
    expect((await colsListPromise1).status()).toBe(200);

    const tempColName = `KSR E2E ${randomUUID().slice(0, 8)}`;
    const renamedColName = `${tempColName} Renamed`;
    await historyPanel.getByRole("textbox", { name: "New collection name" }).fill(tempColName);
    const createColPromise = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === "/api/conversations/collections" &&
        res.request().method() === "POST",
    );
    await historyPanel.getByRole("button", { name: "Create collection" }).click();
    const createColResp = await createColPromise;
    expect(createColResp.status()).toBe(201);
    const createdColBody = (await createColResp.json()) as { collection_id: string };
    createdCollectionId = createdColBody.collection_id;
    expect(createdCollectionId).toBeTruthy();

    const colCard = historyPanel.locator("div.rounded-lg").filter({ hasText: tempColName }).first();
    await expect(colCard).toBeVisible();
    await colCard.getByRole("button", { name: "Rename", exact: true }).click();
    await historyPanel.getByRole("textbox", { name: "Collection name", exact: true }).fill(renamedColName);
    const renamePromise = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === `/api/conversations/collections/${createdCollectionId}` &&
        res.request().method() === "PATCH",
    );
    await historyPanel.getByRole("button", { name: "Save name", exact: true }).click();
    expect((await renamePromise).status()).toBe(200);
    await expect(historyPanel.getByRole("button", { name: new RegExp(renamedColName) })).toBeVisible();

    // Reload browser and confirm persisted collection remains (#24)
    await page.reload();
    chat = await ensureConsumerChatVisible(page);
    await expect(chat.getByRole("button", { name: "Find conversations" })).toBeEnabled({
      timeout: 30_000,
    });
    await chat.getByRole("button", { name: "Find conversations" }).click();
    const colsAfterReloadPromise = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === "/api/conversations/collections" &&
        res.request().method() === "GET",
    );
    await page.locator("#karen-copilot-history").getByRole("tab", { name: "Collections" }).click();
    expect((await colsAfterReloadPromise).status()).toBe(200);
    await expect(
      page.locator("#karen-copilot-history").getByRole("button", { name: new RegExp(renamedColName) }),
    ).toBeVisible();
    await page.keyboard.press("Escape");

    // Conversation options: collection membership toggle + archive/restore round-trip
    const currentId = (await chat.getAttribute("data-conversation-id"))!;
    await chat.getByRole("button", { name: "Conversation options", exact: true }).click();
    const manageColsPromise = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === "/api/conversations/collections" &&
        res.request().method() === "GET",
    );
    await chat.getByRole("button", { name: "Collections", exact: true }).click();
    expect((await manageColsPromise).status()).toBe(200);

    const addMemberPromise = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname ===
          `/api/conversations/collections/${createdCollectionId}/members/${currentId}` &&
        res.request().method() === "PUT",
    );
    await chat.getByRole("button", { name: `Add to "${renamedColName}"` }).click();
    expect((await addMemberPromise).status()).toBe(200);

    const removeMemberPromise = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname ===
          `/api/conversations/collections/${createdCollectionId}/members/${currentId}` &&
        res.request().method() === "DELETE",
    );
    await chat.getByRole("button", { name: `In "${renamedColName}" (Remove)` }).click();
    expect((await removeMemberPromise).status()).toBe(200);

    archivedConversationId = currentId;
    const archivePromise = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === `/api/conversations/${currentId}` &&
        res.request().method() === "PUT",
    );
    await chat.getByRole("button", { name: "Archive conversation" }).click();
    expect((await archivePromise).status()).toBe(200);

    await chat.getByRole("button", { name: "Conversation options" }).click();
    const restorePromise = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === `/api/conversations/${currentId}` &&
        res.request().method() === "PUT",
    );
    await chat.getByRole("button", { name: "Restore conversation" }).click();
    expect((await restorePromise).status()).toBe(200);
    archivedConversationId = null;

    // Delete temporary collection safely and verify canonical conversation still exists
    await chat.getByRole("button", { name: "Find conversations" }).click();
    const reloadedHistory = page.locator("#karen-copilot-history");
    await reloadedHistory.getByRole("tab", { name: "Collections" }).click();
    const cardToDelete = reloadedHistory
      .locator("div.rounded-lg")
      .filter({ hasText: renamedColName })
      .first();
    await expect(cardToDelete).toBeVisible();
    await cardToDelete.getByRole("button", { name: "Delete", exact: true }).click();
    await expect(reloadedHistory.getByText(/Conversations remain in your history/)).toBeVisible();
    const delColPromise = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === `/api/conversations/collections/${createdCollectionId}` &&
        res.request().method() === "DELETE",
    );
    await reloadedHistory.getByRole("button", { name: "Confirm delete collection", exact: true }).click();
    expect((await delColPromise).status()).toBe(200);
    createdCollectionId = null;
    await expect(reloadedHistory.getByRole("button", { name: new RegExp(renamedColName) })).toHaveCount(0);

    const convCheck = await readAuthorizedSameOriginJson(page, `/api/conversations/${currentId}`);
    expect(convCheck.status).toBe(200);

    // 5. Work resumption brief without duplicate execution (#25)
    const recallBox = reloadedHistory.getByRole("searchbox", { name: "Find a conversation" });
    await recallBox.fill("stopwatch");
    await reloadedHistory.getByRole("button", { name: "Search", exact: true }).click();
    const recallTargetHit = reloadedHistory
      .getByRole("group", { name: "Matching conversations" })
      .locator("button[data-conversation-id]")
      .first();
    const recallConvId = (await recallTargetHit.getAttribute("data-conversation-id"))!;
    await recallTargetHit.click();
    await expect(chat).toHaveAttribute("data-conversation-id", recallConvId, { timeout: 30_000 });

    const postsBeforeRecall = executionPosts.length;
    const recallPromise = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === `/api/conversations/${recallConvId}/recall` &&
        res.request().method() === "GET",
    );
    await chat.getByRole("button", { name: "Resume brief" }).click();
    const recallResp = await recallPromise;
    expect(recallResp.status()).toBe(200);
    expect(recallResp.headers()["cache-control"] || "").toContain("no-store");

    const recallPanel = page.locator("#karen-copilot-recall");
    await expect(recallPanel).toBeVisible();
    await expect(recallPanel.getByText(/Read-only resumption summary/)).toBeVisible();

    const refreshBtn = recallPanel.getByRole("button", { name: "Refresh summary" });
    if (await refreshBtn.isVisible({ timeout: 2000 }).catch(() => false)) {
      const refreshPromise = page.waitForResponse(
        (res) =>
          new URL(res.url()).pathname === `/api/conversations/${recallConvId}/recall/refresh` &&
          res.request().method() === "POST",
      );
      await refreshBtn.click();
      const refreshResp = await refreshPromise;
      expect(refreshResp.status()).toBe(200);
      expect(refreshResp.headers()["cache-control"] || "").toContain("no-store");
    }

    const relatedButtons = recallPanel.locator("ul li button");
    if ((await relatedButtons.count()) > 0) {
      await expect(recallPanel.getByText("Related conversations")).toBeVisible();
      await relatedButtons.first().click();
      await page.waitForTimeout(1000);
    }

    expect(executionPosts.length).toBe(postsBeforeRecall);
    await page.keyboard.press("Escape");
    expect(pageErrors).toEqual([]);
  } finally {
    await cleanupTempState(page, approvedOrigin, createdCollectionId, archivedConversationId);
  }
});
