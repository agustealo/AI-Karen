import { test, expect } from '@playwright/test';

const enabled = process.env.KAREN_SMOKE_FIRST_RUN_BROWSER_PROOF === 'true';

test('KUX-FIRST-RUN: recover a committed bootstrap with a withheld response', async ({ page, context, playwright }) => {
  test.skip(!enabled, 'Requires the disposable production first-run smoke stack');
  test.setTimeout(120_000);
  const origin = new URL(process.env.KAREN_BASE_URL || '');
  if (origin.protocol !== 'http:' || origin.hostname !== '127.0.0.1' ||
      !origin.port || origin.username || origin.password || origin.pathname !== '/' ||
      origin.search || origin.hash) {
    throw new Error('Disposable loopback web origin required');
  }
  const email = process.env.KAREN_FIRST_RUN_EMAIL;
  const password = process.env.KAREN_FIRST_RUN_PASSWORD;
  const name = process.env.KAREN_FIRST_RUN_NAME;
  if (!email || !email.endsWith('@example.invalid') || !password || !name) {
    throw new Error('Disposable owner credentials required');
  }
  // The forwarding context has its own cookie jar. Do not deliver the
  // successful bootstrap response or its cookies to the browser under test.
  const forwarder = await playwright.request.newContext({
    baseURL: origin.origin,
  });
  let posts = 0;
  let committed = false;
  try {
    const initial = await forwarder.get('/api/auth/first-run', { maxRetries: 0 });
    expect(initial.status()).toBe(200);
    expect((await initial.json()).first_run_required).toBe(true);
    await page.route('**/api/auth/first-run/setup', async (route) => {
      posts += 1;
      try {
        const req = route.request();
        if (posts !== 1 || req.method() !== 'POST' ||
            req.url() !== origin.origin + '/api/auth/first-run/setup') {
          throw new Error('Unexpected bootstrap request');
        }
        const body = req.postDataBuffer();
        if (!body) throw new Error('Missing bootstrap request');
        const upstream = await forwarder.post(req.url(), {
          data: body,
          headers: { 'content-type': 'application/json', origin: origin.origin },
          maxRedirects: 0,
          maxRetries: 0,
          timeout: 9_000,
        });
        committed = upstream.status() === 201;
        await upstream.dispose();
      } finally {
        await route.abort('failed');
      }
    });
    await page.goto('/setup');
    await page.getByRole('button', { name: 'Continue' }).click();
    await page.getByLabel('Full name').fill(name);
    await page.getByLabel('Email').fill(email);
    await page.getByLabel('Password', { exact: true }).fill(password);
    await page.getByLabel('Confirm password').fill(password);
    await page.getByRole('button', { name: 'Create owner' }).click();
    await expect(page.getByRole('button', { name: 'Check installation state' })).toBeVisible();
    expect(committed).toBe(true);
    expect(posts).toBe(1);
    await expect(page.getByRole('button', { name: 'Create owner' })).toBeDisabled();
    await expect(page.getByRole('heading', { name: 'Karen is ready' })).not.toBeVisible();
    expect((await context.cookies()).some(cookie => cookie.name === 'kari_session')).toBe(false);
    expect(await page.evaluate(() => localStorage.getItem('access_token') === null)).toBe(true);

    await page.getByRole('button', { name: 'Check installation state' }).click();
    await expect(page).toHaveURL(/\/login(?:\?|$)/);
    await expect(page.getByRole('button', { name: 'Sign in' })).toBeEnabled();
    await page.getByLabel('Email', { exact: true }).fill(email);
    await page.getByLabel('Password', { exact: true }).fill(password);
    const signedIn = page.waitForResponse(response =>
      response.url() === origin.origin + '/api/auth/login' &&
      response.request().method() === 'POST');
    await page.getByRole('button', { name: 'Sign in' }).click();
    expect((await signedIn).status()).toBe(200);
    // APIRequestContext shares browser cookies, not localStorage. Explicitly
    // verify a protected cookie-backed identity without a bearer header.
    await expect.poll(async () => {
      const response = await context.request.get('/api/auth/me', { maxRedirects: 0, maxRetries: 0 });
      try {
        if (response.status() !== 200) return false;
        const user = await response.json();
        return user.email === email && Boolean(user.user_id) && Boolean(user.tenant_id) &&
          user.is_active === true && Array.isArray(user.roles) &&
          user.roles.includes('admin') && user.roles.includes('user');
      } finally {
        await response.dispose();
      }
    }).toBe(true);
    expect((await context.cookies()).some(cookie => cookie.name === 'kari_session' && cookie.httpOnly)).toBe(true);
    expect(posts).toBe(1);
  } finally {
    await forwarder.dispose();
  }
});
