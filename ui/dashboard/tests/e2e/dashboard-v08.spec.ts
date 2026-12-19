import { test, expect, type Page } from '@playwright/test';

const DASHBOARD = '/dashboard';

// The connect screen: what /dashboard shows with no saved token. No API is
// mocked here (specs that need a connected dashboard use fixtures/dashboard.ts);
// these tests cover only the disconnected first screen.

/** Open /dashboard and wait until the connect form itself has rendered. */
async function openConnectScreen(page: Page): Promise<void> {
  await page.goto(DASHBOARD);
  // Render first: the connect screen's h1, not an error fallback or a blank shell.
  await expect(page.getByRole('heading', { level: 1, name: /Connect to\s+nova serve/ })).toBeVisible();
}

const serverUrl = (page: Page) => page.getByRole('textbox', { name: 'Server URL' });
// A password input has no ARIA role, so it is found by its label.
const sessionToken = (page: Page) => page.getByLabel('Session token');
const connectButton = (page: Page) => page.getByRole('button', { name: /Connect/ });

test('dashboard: page loads without JS errors', async ({ page }) => {
  const errors: string[] = [];
  page.on('console', (msg) => {
    if (msg.type() === 'error') errors.push(msg.text());
  });
  page.on('pageerror', (err) => errors.push(String(err)));
  await openConnectScreen(page);
  await page.waitForLoadState('networkidle');
  expect(errors).toEqual([]);
});

test('dashboard: ConnectPanel is shown when not connected', async ({ page }) => {
  await openConnectScreen(page);
  await expect(page.getByRole('main')).toBeVisible();
  await expect(serverUrl(page)).toBeVisible();
});

test('dashboard: ConnectPanel shows nova serve connection form', async ({ page }) => {
  await openConnectScreen(page);
  // A served build defaults the URL field to the address the page came from.
  await expect(serverUrl(page)).toHaveValue(new URL(page.url()).origin);
  await expect(sessionToken(page)).toBeVisible();
  await expect(sessionToken(page)).toHaveAttribute('type', 'password');
  await expect(connectButton(page)).toBeVisible();
});

test('dashboard: ConnectPanel submit is disabled without input', async ({ page }) => {
  await openConnectScreen(page);
  // The token is empty on first load, so Connect is disabled.
  await expect(connectButton(page)).toBeDisabled();
});

test('dashboard: ConnectPanel token field accepts input', async ({ page }) => {
  await openConnectScreen(page);
  await sessionToken(page).fill('test-token-value');
  await expect(sessionToken(page)).toHaveValue('test-token-value');
  // URL (pre-filled) and token both set: Connect becomes enabled.
  await expect(connectButton(page)).toBeEnabled();
});
