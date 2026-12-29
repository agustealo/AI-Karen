import { expect, test, type Page } from '@playwright/test';
import { DASHBOARD_ROUTE, LAUNCHER_LABELS } from './searchVisualContract';

/**
 * KIS-UX-12I consumer acceptance: the real signed-in journeys, with no route
 * interception and no fixtures. Every assertion here reads what the running
 * stack actually returned (authentication, search execution, retrieval,
 * citation selection, persistence).
 *
 * Opt-in: KIS_CONSUMER_JOURNEY=1 (it is deliberately excluded from the capture
 * matrix so visual runs stay deterministic). Requires KIS_VISUAL_AUTH=1 and
 * KIS_AUTH_STORAGE_STATE, and a healthy local API + SearXNG.
 */
const AUTH_READY = process.env.KIS_VISUAL_AUTH === '1' && Boolean(process.env.KIS_AUTH_STORAGE_STATE);
const JOURNEY = process.env.KIS_CONSUMER_JOURNEY === '1';

async function openSearch(page: Page) {
  await page.goto(DASHBOARD_ROUTE);
  const advanced = page.getByRole('button', { name: LAUNCHER_LABELS[0], exact: true });
  await advanced.waitFor({ state: 'visible', timeout: 180_000 });
  await advanced.click({ timeout: 30_000 });
  const search = page.getByRole('button', { name: LAUNCHER_LABELS[1], exact: true });
  await search.waitFor({ state: 'visible', timeout: 120_000 });
  await search.click({ timeout: 30_000 });
  await page.getByLabel('Search question').waitFor({ state: 'visible', timeout: 180_000 });
  expect(page.url()).not.toMatch(/\/login/);
}

test.describe('Intelligent Search consumer acceptance (live stack)', () => {
  test.skip(!JOURNEY, 'Requires KIS_CONSUMER_JOURNEY=1 (live stack, no fixtures)');
  test.skip(!AUTH_READY, 'Requires KIS_VISUAL_AUTH=1 and KIS_AUTH_STORAGE_STATE');

  test('signed-in discovery, search, evidence, follow-up and library lifecycle', async ({ browser }) => {
    const context = await browser.newContext({
      viewport: { width: 1280, height: 900 },
      reducedMotion: 'reduce',
      storageState: process.env.KIS_AUTH_STORAGE_STATE,
    });
    const page = await context.newPage();
    await openSearch(page);

    // 1. Discovery is the real unsearched state.
    await expect(page.getByRole('heading', { name: 'What do you want to explore?' })).toBeVisible({ timeout: 60_000 });
    console.log('JOURNEY discovery=visible');

    // 2. Real search execution.
    const query = `Jamaica news ${Date.now()}`;
    await page.getByLabel('Search question').fill(query);
    await page.getByRole('button', { name: 'Search', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Search evidence' })).toBeVisible({ timeout: 300_000 });
    console.log(`JOURNEY search=completed query=${query}`);

    // 3. Evidence truth: either a grounded answer or an explicit no-answer notice.
    const answer = page.getByRole('heading', { name: 'Answer' });
    const noAnswer = page.getByText('No grounded model answer was returned for this search.');
    await expect(answer.or(noAnswer).first()).toBeVisible({ timeout: 30_000 });
    const sourcesLine = await page.getByText(/\d+ sources? · \d+ websites?/).first().textContent().catch(() => null);
    console.log(`JOURNEY answer=${await answer.isVisible() ? 'grounded' : 'none'} evidence=${sourcesLine ?? 'unreadable'}`);

    // 4. Citation selection opens the inspector and preserves the lens. A live
    // search may return sources without citations; that is recorded, not
    // skipped silently, and the remaining journeys still execute.
    const citation = page.getByRole('button', { name: /show cited source/i }).first();
    const hasCitation = await citation.count() > 0;
    let selected = false;
    console.log(`JOURNEY citations=${hasCitation ? 'present' : 'none'}`);
    if (hasCitation) {
      await citation.click({ timeout: 30_000 });
    } else {
      // No citations in live evidence: select a retrieved source through the
      // canonical Sources lens, which is the same inspector entry point.
      await page.getByRole('button', { name: /show sources search information/i }).click({ timeout: 30_000 });
      const nextSource = page.getByRole('button', { name: 'Next source' });
      await expect(nextSource).toBeEnabled({ timeout: 30_000 });
      await nextSource.click({ timeout: 30_000 });
    }
    await expect(page.getByText('Selected source')).toBeVisible({ timeout: 30_000 });
    selected = true;
    const resultsTab = page.getByRole('button', { name: /show results search information/i });
    if (hasCitation && await resultsTab.count() > 0) {
      await expect(resultsTab).toHaveAttribute('aria-current', 'page');
    }
    console.log(`JOURNEY citation=inspector_open via=${hasCitation ? 'citation' : 'source_row'}`);

    // 5. Inspector resize: the pane follows the control and never disappears.
    await page.setViewportSize({ width: 1536, height: 900 });
    await page.waitForTimeout(400);
    const slider = page.getByLabel('Details width');
    if (await slider.count() > 0) {
      const before = await page.locator('[data-region="evidence-inspector"]').evaluate((el) => el.getBoundingClientRect().width);
      await slider.evaluate((element) => {
        const input = element as HTMLInputElement;
        input.value = '340';
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
      });
      await expect
        .poll(async () => page.locator('[data-region="evidence-inspector"]').evaluate((el) => Math.round(el.getBoundingClientRect().width)), { timeout: 10_000 })
        .toBeGreaterThan(before);
      const after = await page.locator('[data-region="evidence-inspector"]').evaluate((el) => Math.round(el.getBoundingClientRect().width));
      const reading = await page.locator('[data-region="reading-column"]').evaluate((el) => {
        const style = getComputedStyle(el);
        return Math.round(el.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight));
      });
      expect(reading).toBeGreaterThanOrEqual(540);
      console.log(`JOURNEY inspector=${before}->${after} reading=${reading}`);
    }

    // 6. Mobile interaction: 390px keeps the same task operable. The inline
    // pane cannot fit at 390, so the same selection is presented as the modal
    // dialog automatically — no second click required.
    if (selected) {
      await page.setViewportSize({ width: 390, height: 900 });
      await page.waitForTimeout(500);
      const dialog = page.getByRole('dialog', { name: 'Evidence inspector' });
      await expect(dialog).toBeVisible({ timeout: 30_000 });
      const closeTarget = await dialog.getByRole('button', { name: /close evidence inspector/i }).evaluate((el) => el.getBoundingClientRect().height);
      expect(closeTarget).toBeGreaterThanOrEqual(44);
      await page.keyboard.press('Escape');
      await expect(dialog).toHaveCount(0);
      console.log(`JOURNEY mobile=dialog close_target=${closeTarget}`);
      await page.setViewportSize({ width: 1280, height: 900 });
      await page.waitForTimeout(300);
    } else {
      const submit = page.getByRole('button', { name: 'Search', exact: true });
      const submitHeight = await submit.evaluate((el) => el.getBoundingClientRect().height);
      expect(submitHeight).toBeGreaterThanOrEqual(44);
      console.log(`JOURNEY mobile=no_citation submit_target=${submitHeight}`);
    }

    // 7. Save, restore, rename and delete through the canonical library.
    const title = `Acceptance ${Date.now()}`;
    await page.getByRole('button', { name: 'Save to library' }).click({ timeout: 30_000 });
    await page.getByLabel('Title').fill(title);
    await page.getByRole('button', { name: 'Save', exact: true }).click({ timeout: 30_000 });
    await expect(page.getByText(new RegExp(`Saved .*${title.slice(0, 10)}`))).toBeVisible({ timeout: 60_000 });
    console.log(`JOURNEY save=${title}`);

    await page.getByRole('button', { name: 'Library', exact: true }).click({ timeout: 30_000 });
    await expect(page.getByRole('heading', { name: 'Research library' })).toBeVisible({ timeout: 30_000 });
    const card = page.locator('li', { hasText: title }).first();
    await card.getByRole('button', { name: new RegExp(`Rename ${title}`) }).click({ timeout: 30_000 });
    const renamed = `${title} renamed`;
    await page.getByLabel('Investigation title').fill(renamed);
    await card.getByRole('button', { name: 'Save', exact: true }).click({ timeout: 30_000 });
    await expect(page.getByText(renamed)).toBeVisible({ timeout: 60_000 });
    console.log('JOURNEY rename=ok');

    const renamedCard = page.locator('li', { hasText: renamed }).first();
    await renamedCard.getByRole('button', { name: new RegExp(`Delete ${renamed}`) }).click({ timeout: 30_000 });
    await page.getByRole('button', { name: 'Confirm delete' }).click({ timeout: 30_000 });
    await expect(page.getByText(renamed)).toHaveCount(0, { timeout: 60_000 });
    console.log('JOURNEY delete=ok');

    // 8. Follow-up drafts into Karen chat. This leg runs last because a ready
    // chat accepts the draft and the workspace hands over to the conversation.
    const followUp = page.getByLabel('Follow-up question');
    await followUp.scrollIntoViewIfNeeded();
    await followUp.fill('Which of these sources is primary evidence?');
    await page.getByRole('button', { name: 'Ask in chat' }).click({ timeout: 30_000 });
    await expect(
      page.getByText(/Follow-up on an Intelligent Search investigation/i).or(
        page.getByText(/Follow-up added to the chat draft/i),
      ).first(),
    ).toBeVisible({ timeout: 60_000 });
    console.log('JOURNEY followup=draft_accepted');

    await context.close();
  });
});
