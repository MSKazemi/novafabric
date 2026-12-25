/**
 * Issue #276: one click from an alert or incident opens a read-only triage panel that links
 * the exact run, says plainly when no run is linked, and only offers copyable commands.
 */
import { test, expect } from '@playwright/test';
import { gotoDashboard, INCIDENTS, mockApi } from './fixtures/dashboard';

const capsule = (id: string) => ({
  run_id: id, capsule_path: `/capsules/${id}`, manifest: { run_id: id, status: 'success' },
  trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
});

const ALERTS = {
  total: 2,
  alerting_configured: true,
  alerts: [
    {
      id: 'EVT-SEAL', timestamp: '2026-11-20T10:00:00+00:00', event_type: 'ops.seal.verify_failed',
      severity: 'critical', subject: 'capsule:3f2a', outcome: 'delivered', endpoint_id: 'webhook-1',
      attempts: 1, capsule_dir: '/capsules/3f2a', claimed_run_id: 'run-001',
      first_divergence: { path: 'model-calls.jsonl', reason: 'modified', stream: 'model_calls', divergent_files: 1 },
    },
    {
      id: 'E-Q', timestamp: '2026-11-20T09:00:00+00:00', event_type: 'ops.quota.breached',
      severity: 'critical', subject: 'quota:capsules', outcome: 'emitted', endpoint_id: null,
      attempts: 0, capsule_dir: null, claimed_run_id: null, first_divergence: null,
    },
  ],
};

test('alert triage targets the failed capsule, labels the claimed run not verified, posts nothing', async ({ page }) => {
  await mockApi(page, { '/api/alerts/recent': { body: ALERTS } });
  await gotoDashboard(page, 'tab=alerts');
  await expect(page.getByRole('button', { name: 'Triage alert ops.seal.verify_failed about capsule:3f2a' })).toBeVisible();
  // From here on, the triage journey must not send a single non-GET API request,
  // and must not load the run the failed capsule merely claims.
  const posts: string[] = [];
  const runLoads: string[] = [];
  page.on('request', (r) => {
    const path = new URL(r.url()).pathname;
    if (r.method() !== 'GET' && path.startsWith('/api/')) posts.push(r.url());
    if (path.startsWith('/api/runs/')) runLoads.push(path);
  });

  await page.getByRole('button', { name: 'Triage alert ops.seal.verify_failed about capsule:3f2a' }).click();
  const panel = page.getByRole('dialog', { name: /Triage — ops.seal.verify_failed/ });
  await expect(panel).toBeVisible();
  await expect(panel.getByText('/capsules/3f2a', { exact: true })).toBeVisible();
  await expect(panel.getByText('nova verify /capsules/3f2a --json')).toBeVisible();
  await expect(panel.getByText('model-calls.jsonl', { exact: true })).toBeVisible();
  const claim = panel.getByRole('note', { name: 'Run claim, not verified' });
  await expect(claim).toContainText('does not vouch for');
  await expect(claim.getByRole('link')).toHaveCount(0);
  await expect(panel.getByRole('link', { name: /^Open in the Run Explorer \(not verified\): Run run-001$/ })).toHaveAttribute(
    'href', /\?tab=runs&run=run-001$/,
  );

  await page.keyboard.press('Escape');
  await expect(panel).toHaveCount(0);
  expect(posts).toEqual([]);
  expect(runLoads).toEqual([]);
});

test('an alert without a recorded run says so instead of guessing', async ({ page }) => {
  await mockApi(page, { '/api/alerts/recent': { body: ALERTS } });
  await gotoDashboard(page, 'tab=alerts');
  await expect(page.getByRole('button', { name: 'Triage alert ops.quota.breached about quota:capsules' })).toBeVisible();
  await page.getByRole('button', { name: 'Triage alert ops.quota.breached about quota:capsules' }).click();
  const panel = page.getByRole('dialog', { name: /Triage — ops.quota.breached/ });
  await expect(panel.getByText('No run linked — the alert source did not record a run id.')).toBeVisible();
  await expect(panel.getByRole('link', { name: /Open run/ })).toHaveCount(0);
});

test('a run of another tenant behind an alert is reported refused, never not-found or shown', async ({ page }) => {
  const REASON = 'run belongs to another tenant';
  await mockApi(page, {
    '/api/alerts/recent': { body: ALERTS },
    '/api/runs/run-001': { status: 403, body: { detail: REASON } },
  });
  await gotoDashboard(page, 'tab=alerts');
  await page.getByRole('button', { name: 'Triage alert ops.seal.verify_failed about capsule:3f2a' }).click();
  const panel = page.getByRole('dialog', { name: /Triage — ops.seal.verify_failed/ });
  await panel.getByRole('link', { name: 'Open in the Run Explorer (not verified): Run run-001', exact: true }).click();

  await expect.poll(() => new URL(page.url()).searchParams.get('run')).toBe('run-001');
  const refusal = page.getByRole('alert').filter({ hasText: 'Refused: run detail' });
  await expect(refusal).toContainText('the server refused access to this run, so nothing from it is shown.');
  await expect(refusal).toContainText(REASON);
  await expect(page.getByText(/no run with this ID is in the store/)).toHaveCount(0);
  // Nothing of the refused run is rendered: no inspector header names it.
  await expect(page.getByRole('main').locator('header h2').filter({ hasText: /^run-001$/ })).toHaveCount(0);
});

test('incident triage opens from the row, and Open run lands on that run with Back returning', async ({ page }) => {
  await mockApi(page, {
    '/api/incidents': { body: INCIDENTS },
    '/api/runs/run-001': { body: capsule('run-001') },
  });
  await gotoDashboard(page, 'tab=incidents');
  await expect(page.getByRole('button', { name: 'Triage incident Fixture incident' })).toBeVisible();
  await page.getByRole('button', { name: 'Triage incident Fixture incident' }).click();
  const panel = page.getByRole('dialog', { name: /Triage — Fixture incident/ });
  await expect(panel.getByText('nova incident status inc-001')).toBeVisible();
  await expect(panel.getByText('/capsules/run-001', { exact: true })).toBeVisible();

  await panel.getByRole('link', { name: 'Open run run-001 in the Runs tab' }).click();
  await expect.poll(() => new URL(page.url()).searchParams.get('run')).toBe('run-001');
  await page.goBack();
  await expect.poll(() => new URL(page.url()).searchParams.get('tab')).toBe('incidents');
});

test('keyboard only: an incident status change is previewed, confirmed once, and keeps focus', async ({ page }) => {
  const posts: string[] = [];
  let status = 'open';
  await mockApi(page);
  // Stateful: the list reflects the transition, as the store does.
  await page.route('**/api/incidents**', (route) => {
    const request = route.request();
    if (request.method() === 'POST') {
      posts.push(`${new URL(request.url()).pathname} ${request.postData()}`);
      status = 'reported';
      return route.fulfill({ json: { ok: true, incident: { ...INCIDENTS.incidents[0], status } } });
    }
    return route.fulfill({ json: { ...INCIDENTS, incidents: [{ ...INCIDENTS.incidents[0], status }] } });
  });
  for (const viewport of [{ width: 1280, height: 800 }, { width: 390, height: 844 }]) {
    status = 'open';
    posts.length = 0;
    await page.setViewportSize(viewport);
    await gotoDashboard(page, 'tab=incidents');
    const next = page.getByRole('button', { name: '→ reported' });
    const triage = page.getByRole('button', { name: 'Triage incident Fixture incident' });
    await next.focus();
    await page.keyboard.press('Enter');
    const dialog = page.getByRole('dialog', { name: 'Mark incident reported?' });
    // The dialog is whole and on screen, not clipped by the table row it was opened from.
    const confirm = dialog.getByRole('button', { name: 'Mark reported' });
    await expect(confirm).toBeInViewport({ ratio: 1 });
    // Focus starts on Cancel: pressing Enter twice changes nothing.
    await expect(dialog.getByRole('button', { name: 'Cancel' })).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(dialog).toHaveCount(0);
    await expect(next).toBeFocused();
    await page.keyboard.press('Enter');
    await page.keyboard.press('Escape');
    await expect(next).toBeFocused();
    expect(posts).toEqual([]);

    await page.keyboard.press('Enter');
    await page.keyboard.press('Tab');
    await expect(confirm).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(page.getByRole('button', { name: '→ closed' })).toBeVisible();
    expect(posts).toEqual(['/api/incidents/inc-001/transition {"to_status":"reported","from_status":"open"}']);
    await expect.poll(() => page.evaluate(() => document.activeElement !== document.body)).toBe(true);
    await expect(triage.or(page.getByRole('button', { name: '→ closed' })).and(page.locator(':focus'))).toHaveCount(1);
  }
});
