import { test, expect } from '@playwright/test';

test.describe('first-run setup', () => {
  test('routes a fresh installation through readiness and backend-confirmed owner creation', async ({ page }) => {
    let firstRunChecks = 0;

    await page.route('**/api/auth/first-run', async (route) => {
      firstRunChecks += 1;
      const configured = firstRunChecks > 1;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          first_run_required: !configured,
          message: configured ? 'System already configured' : 'First-run setup required',
        }),
      });
    });

    await page.route('**/api/health', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          status: 'ok',
          backend_ready: true,
        }),
      });
    });

    await page.route('**/api/auth/health', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ status: 'healthy' }),
      });
    });

    await page.route('**/api/auth/first-run/setup', async (route) => {
      const request = route.request();
      const payload = request.postDataJSON();

      expect(payload.email).toBe('owner@example.com');
      expect(payload.full_name).toBe('Karen Owner');
      expect(payload.password).toBe(payload.confirm_password);

      await route.fulfill({
        status: 201,
        contentType: 'application/json',
        body: JSON.stringify({
          access_token: 'test-access-token',
          refresh_token: 'test-refresh-token',
          token_type: 'bearer',
          expires_in: 3600,
          user: {
            user_id: 'owner-1',
            email: 'owner@example.com',
            full_name: 'Karen Owner',
            roles: ['admin', 'user'],
            is_active: true,
            tenant_id: 'default',
            preferences: {},
          },
          permissions: ['admin:*'],
          message: 'First admin user created and authenticated successfully',
        }),
      });
    });

    await page.goto('/setup');

    await expect(page.getByRole('heading', { name: 'System check' })).toBeVisible();
    await expect(page.getByText('Karen API')).toBeVisible();
    await expect(page.getByText('Authentication')).toBeVisible();
    await expect(page.getByText('Database')).toBeVisible();

    await page.getByRole('button', { name: 'Continue' }).click();
    await expect(page.getByRole('heading', { name: 'Create the installation owner' })).toBeVisible();

    await page.getByLabel('Full name').fill('Karen Owner');
    await page.getByLabel('Email').fill('owner@example.com');
    await page.getByLabel('Password', { exact: true }).fill('StrongOwner!2026');
    await page.getByLabel('Confirm password').fill('StrongOwner!2026');

    await page.getByRole('button', { name: 'Create owner' }).click();

    await expect(page.getByRole('heading', { name: 'Karen is ready' })).toBeVisible();
    await expect(page.getByText('Installation owner created')).toBeVisible();
    expect(firstRunChecks).toBeGreaterThanOrEqual(2);

    await expect.poll(async () => page.evaluate(() => localStorage.getItem('access_token'))).toBe('test-access-token');
    await expect.poll(async () => page.evaluate(() => localStorage.getItem('kari_session_expected'))).toBe('true');
  });

  test('does not declare setup complete until the backend confirms it', async ({ page }) => {
    await page.route('**/api/auth/first-run', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          first_run_required: true,
          message: 'First-run setup required',
        }),
      });
    });

    await page.route('**/api/health', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          status: 'ok',
          backend_ready: true,
        }),
      });
    });

    await page.route('**/api/auth/health', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
    });

    await page.route('**/api/auth/first-run/setup', async (route) => {
      await route.fulfill({
        status: 201,
        contentType: 'application/json',
        body: JSON.stringify({
          access_token: 'test-access-token',
          refresh_token: 'test-refresh-token',
          token_type: 'bearer',
          expires_in: 3600,
          user: {
            user_id: 'owner-1', tenant_id: 'default', email: 'owner@example.com',
            full_name: 'Karen Owner', roles: ['admin', 'user'], is_active: true, preferences: {},
          },
          permissions: ['admin:*'],
          message: 'Created',
        }),
      });
    });

    await page.goto('/setup');
    await page.getByRole('button', { name: 'Continue' }).click();
    await page.getByLabel('Full name').fill('Karen Owner');
    await page.getByLabel('Email').fill('owner@example.com');
    await page.getByLabel('Password', { exact: true }).fill('StrongOwner!2026');
    await page.getByLabel('Confirm password').fill('StrongOwner!2026');
    await page.getByRole('button', { name: 'Create owner' }).click();

    await expect(page.getByRole('heading', { name: 'Create the installation owner' })).toBeVisible();
    await expect(page.getByText(/backend has not confirmed setup completion/i)).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Karen is ready' })).not.toBeVisible();
    await expect(page.getByRole('button', { name: 'Create owner' })).toBeDisabled();
    await expect(page.getByRole('button', { name: 'Check installation state' })).toBeVisible();
  });

  test('keeps setup blocked when the first-run response is not authoritative', async ({ page }) => {
    await page.route('**/api/auth/first-run', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ message: 'Missing first-run decision' }),
      });
    });

    await page.goto('/setup');
    await expect(page.getByText('Invalid setup status response.')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Continue' })).toBeDisabled();
    await expect(page.getByRole('button', { name: 'Check again' })).toBeVisible();
    await expect(page).toHaveURL(/\/setup/);
  });

  for (const failure of ['lost', 'malformed'] as const) {
    test(`recovers a committed owner creation with a ${failure} response without replaying bootstrap`, async ({ page }) => {
      let configured = false;
      let posts = 0;
      await page.route('**/api/auth/first-run', (route) => route.fulfill({
        status: 200,
        json: { first_run_required: !configured, message: configured ? 'Configured' : 'Setup required' },
      }));
      await page.route('**/api/health', (route) => route.fulfill({
        status: 200, json: { status: 'ok', backend_ready: true },
      }));
      await page.route('**/api/auth/health', (route) => route.fulfill({
        status: 200, json: { status: 'healthy' },
      }));
      await page.route('**/api/auth/first-run/setup', async (route) => {
        posts += 1;
        configured = true;
        if (failure === 'lost') {
          await route.abort('failed');
        } else {
          await route.fulfill({ status: 201, json: {} });
        }
      });
      await page.goto('/setup');
      await page.getByRole('button', { name: 'Continue' }).click();
      await page.getByLabel('Full name').fill('Karen Owner');
      await page.getByLabel('Email').fill('owner@example.com');
      await page.getByLabel('Password', { exact: true }).fill('StrongOwner!2026');
      await page.getByLabel('Confirm password').fill('StrongOwner!2026');
      await page.getByRole('button', { name: 'Create owner' }).click();
      await expect(page.getByRole('button', { name: 'Create owner' })).toBeDisabled();
      await expect(page.getByRole('heading', { name: 'Karen is ready' })).not.toBeVisible();
      await page.getByRole('button', { name: 'Check installation state' }).click();
      await expect(page).toHaveURL(/\/login/);
      expect(posts).toBe(1);
      await expect.poll(() => page.evaluate(() => localStorage.getItem('access_token'))).toBeNull();
    });

  }

  test('redirects configured installations away from setup', async ({ page }) => {
    await page.route('**/api/auth/first-run', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          first_run_required: false,
          message: 'System already configured',
        }),
      });
    });

    await page.goto('/setup');
    await expect(page).toHaveURL(/\/login/);
  });
});
