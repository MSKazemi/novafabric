/**
 * Live smoke path per major dashboard tab, against a real `nova serve`.
 *
 * Each test asserts one thing a mocked-API spec cannot: that the shipped bundle,
 * the real routes and a real capsule store agree. Skipped (not failed) when no
 * browser or no novafabric interpreter is available, except under
 * NOVA_E2E_REQUIRED=1 (CI), where that fails; see serve-fixture.ts. CI runs it in
 * the `browser-gates` job against a `novafabric[serve]` install and the fresh
 * `npm run build:dashboard` bundle.
 */
import { join } from 'node:path';
import { test, expect, type Page } from '@playwright/test';
import { redactServeLog, skipReason, startServer, type LiveServer, seedConnection } from './serve-fixture';

let server: LiveServer;
const reason = skipReason();
// CI (the browser-gates job) sets NOVA_E2E_REQUIRED=1: there a skip would be a
// gate that passes without running, so it fails with the reason instead.
if (reason !== null && process.env.NOVA_E2E_REQUIRED === '1') {
  throw new Error(`live nova serve smoke is required here but cannot run: ${reason}`);
}

test.describe('live nova serve', () => {
  test.skip(reason !== null, reason ?? '');
  test.describe.configure({ mode: 'serial' });

  test.beforeAll(async ({}, testInfo) => {
    // Redacted server output, uploaded with the job's test-results artifact.
    server = await startServer(2, { logFile: join(testInfo.project.outputDir, 'nova-serve.log') });
  });
  test.afterAll(async () => {
    await server?.stop();
  });

  const open = async (page: Page, tab = '') => {
    await seedConnection(page, server);
    await page.goto(`${server.base}/dashboard${tab ? `?tab=${tab}` : ''}`);
  };

  test('home: connects and lists the seeded runs', async ({ page }) => {
    await open(page);
    await expect(page.getByText('connected', { exact: true })).toBeVisible();
    await expect(page.getByText('total runs')).toBeVisible();
    await expect(page.getByText('Recent Activity')).toBeVisible();
    await expect(page.getByText('SUCCESS').first()).toBeVisible();
  });

  test('runs: list, saved view, evidence cart, copy button is not nested', async ({ page }) => {
    await open(page, 'runs');
    // Render first: a seeded run's row button (its command), not an error or loading state.
    await expect(page.getByRole('button', { name: /python3 .*job\.py/ }).first()).toBeVisible();
    const row = page.locator('[class*="group/run"]').first();
    await expect(row).toBeVisible();
    // A <button> inside a <button> is invalid HTML and breaks keyboard/AT use.
    await expect(page.locator('button button')).toHaveCount(0);

    // The saved views are behind "More filters".
    await page.getByRole('button', { name: 'More filters' }).click();
    await page.getByPlaceholder(/save current as/i).fill('live-e2e-view');
    await page.getByRole('button', { name: 'Save', exact: true }).click();
    await expect(page.getByRole('button', { name: /live-e2e-view/ }).first()).toBeVisible();

    // The row's actions show on hover, and the saved view can still move the rows.
    await expect(async () => {
      await row.hover();
      await row.getByRole('button', { name: /to the evidence cart/ }).click({ timeout: 2_000 });
    }).toPass();
    await expect(page.getByTestId('evidence-cart')).toContainText('(1)');
    await page.getByTestId('cart-export').click();
    await expect(page.getByRole('dialog', { name: 'Confirm cart export' })).toBeVisible();
    await page.getByRole('button', { name: 'Cancel' }).click();
    await expect(page.getByRole('dialog', { name: 'Confirm cart export' })).toHaveCount(0);
  });

  test('analytics: the runs index is computable for a default serve', async ({ request }) => {
    const r = await request.get(`${server.base}/api/analytics/summary`, {
      headers: { Authorization: `Bearer ${server.token}` },
    });
    expect(r.ok()).toBeTruthy();
    const body = await r.json();
    expect(body.aggregate.condition).not.toBe('source_unavailable');
  });

  test('alerts: with no alert endpoint configured, counts read unknown, not zero', async ({ page }) => {
    await open(page, 'alerts');
    await expect(page.getByTestId('alerting-off')).toContainText('does not mean nothing failed');
    await expect(page.getByTestId('alert-counts')).toContainText('unknown');
    await expect(page.getByTestId('alert-source')).toContainText('not a confirmed zero');
  });

  test('incidents: a status change is confirmed in the dashboard and reaches the store', async ({ page, request }) => {
    const headers = { Authorization: `Bearer ${server.token}` };
    const opened = await request.post(`${server.base}/api/incidents`, {
      headers,
      data: { title: 'Live e2e incident', classification: 'privacy', severity: 'high' },
    });
    const { incident } = await opened.json();
    await open(page, 'incidents');
    await page.getByRole('button', { name: '→ reported' }).click();
    const dialog = page.getByRole('dialog', { name: 'Mark incident reported?' });
    await expect(dialog).toContainText(`nova incident export ${incident.id} --format aim`);
    await dialog.getByRole('button', { name: 'Mark reported' }).click();
    await expect(page.getByRole('button', { name: '→ closed' })).toBeVisible();
    const after = await request.get(`${server.base}/api/incidents/${incident.id}`, { headers });
    expect((await after.json()).incident.status).toBe('reported');
  });

  test('dashboards: empty state names where widgets live', async ({ page }) => {
    await open(page, 'dashboards');
    await expect(page.getByText('No dashboards or widgets installed yet.')).toBeVisible();
  });

  test('evidence: tab renders', async ({ page }) => {
    await open(page, 'evidence');
    await expect(page.getByRole('region', { name: 'Evidence bundles' })).toBeVisible();
  });

  test('compliance: erasure of an unknown subject FAILS with its reason', async ({ page }) => {
    await open(page, 'compliance');
    await expect(page.getByRole('tablist', { name: 'Compliance areas' })).toBeVisible();
    await page.getByRole('tab', { name: /^Privacy/ }).click();
    await page.getByPlaceholder('subject-001 or run_...').fill('live-e2e-unknown-subject');
    await page.getByRole('button', { name: 'Erase now…' }).click();
    await page.getByRole('button', { name: 'Erase now', exact: true }).click(); // confirm dialog
    await expect(page.getByText('FAILED')).toBeVisible();
    await expect(page.getByText(/subject_not_found/)).toBeVisible();
  });

  test('system health names the registry this server uses', async ({ page }) => {
    await open(page);
    await expect(page.getByText(`${server.home}/registry.db`)).toBeVisible();
  });

  test('tabs load without console errors or failed requests', async ({ page }) => {
    const bad: string[] = [];
    page.on('console', (m) => {
      if (m.type() === 'error') bad.push(`console: ${m.text()}`);
    });
    page.on('pageerror', (e) => bad.push(`pageerror: ${e}`));
    page.on('response', (r) => {
      if (r.status() >= 400) bad.push(`http ${r.status()} ${new URL(r.url()).pathname}`);
    });
    for (const tab of ['analytics', 'cost', 'registry', 'lineage', 'audit', 'holds', 'infra', 'admin']) {
      await open(page, tab);
      await expect(page.getByRole('main')).toBeVisible();
      await page.waitForLoadState('networkidle');
    }
    expect(bad).toEqual([]);
  });
});

// No browser and no server: runs even where the live suite is skipped.
test.describe('server log redaction (serve-fixture)', () => {
  const TOKEN = 'tok_9yBbOmL0RhmHgAicnP92THmZU5EMJVCkyfetmASUukk';

  test('removes token and ticket query values and the bare token', () => {
    const log = [
      `Dashboard: http://127.0.0.1:5000/dashboard?token=${TOKEN}`,
      `GET /api/runs/stream?ticket=abc123&x=1 HTTP/1.1`,
      `fingerprint for ${TOKEN}`,
    ].join('\n');
    const out = redactServeLog(log, TOKEN);
    expect(out).not.toContain(TOKEN);
    expect(out).not.toContain('abc123');
    expect(out).toContain('dashboard?token=<redacted>');
    expect(out).toContain('ticket=<redacted>&x=1');
  });

  test('withholds the whole log when a wrapped line still carries the token', () => {
    const wrapped = `│ http://127.0.0.1:5000/dashboard?tok │\n│ =${TOKEN.slice(0, 20)} │\n│ ${TOKEN.slice(20)} │`;
    const out = redactServeLog(wrapped, TOKEN);
    expect(out).toMatch(/^\[nova serve log withheld/);
    expect(out.replace(/[\s│]+/g, '')).not.toContain(TOKEN);
  });
});
