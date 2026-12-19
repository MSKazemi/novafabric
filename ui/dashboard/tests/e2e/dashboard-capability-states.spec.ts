/**
 * #283 in a real browser: what a person sees when the server does not serve a
 * capability, when its capability list can no longer be re-read, and which
 * frontend build they are running.
 *
 * tests/unit/capability-state*.test.tsx pin the rules in jsdom; these pin that the
 * built bundle shows them.
 */
import { fileURLToPath } from 'node:url';
import { test, expect, type Page } from '@playwright/test';
import { frontendDigest } from '../../scripts/frontend-digest.mjs';
import { VERSION, mockApi, gotoDashboard } from './fixtures/dashboard';

const RUN = 'run-001';
const capsule = {
  run_id: RUN, capsule_path: `/capsules/${RUN}`, manifest: { run_id: RUN },
  trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
};

const runActions = (page: Page) => page.getByRole('group', { name: 'Run actions' });

test('run actions are disabled, with the reason and the CLI command, when "runs" is not served', async ({ page }) => {
  const posts: string[] = [];
  page.on('request', (r) => r.method() === 'POST' && posts.push(new URL(r.url()).pathname));
  await mockApi(page, {
    '/api/version': { body: { ...VERSION, capabilities: VERSION.capabilities.filter((c) => c !== 'runs') } },
    [`/api/runs/${RUN}`]: { body: capsule },
  });
  await gotoDashboard(page, `tab=runs&run=${RUN}`);

  const actions = runActions(page);
  for (const name of ['Replay dry-run', 'Forensic replay']) {
    const button = actions.getByRole('button', { name });
    await expect(button).toBeDisabled();
    await expect(button).toHaveAttribute('title', /^Not available on this server: \S/);
  }
  await expect(page.locator('#run-replay-unavailable')).toContainText('nova replay CAPSULE_DIR --mode forensic');
  // "evidence" is still served, so the export stays usable.
  await expect(actions.getByRole('button', { name: 'Export evidence' })).toBeEnabled();
  expect(posts.filter((p) => p.startsWith('/api/runs/'))).toEqual([]);
});

test('a capability list that can no longer be re-read is shown as stale and disables nothing', async ({ page }) => {
  await mockApi(page, { [`/api/runs/${RUN}`]: { body: capsule } });
  let versionDown = false;
  let failedReads = 0;
  await page.route('**/api/version', (route) => {
    if (!versionDown) return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(VERSION) });
    failedReads += 1;
    return route.fulfill({ status: 503, contentType: 'application/json', body: '{"detail":"unavailable"}' });
  });
  await gotoDashboard(page, `tab=runs&run=${RUN}`);
  const forensic = runActions(page).getByRole('button', { name: 'Forensic replay' });
  await expect(forensic).toBeEnabled();
  await expect(page.getByTestId('action-stale')).toHaveCount(0);

  // The list is re-read when the browser comes back online, never on a timer.
  versionDown = true;
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(page.getByTestId('action-stale').first()).toContainText('Could not re-check this server');
  expect(failedReads).toBeGreaterThan(0);
  await expect(forensic).toBeEnabled();
});

test('"About this console" names the build by the digest of the tree it was built from', async ({ page }) => {
  // The same digest for the same inputs: two builds of one tree cannot differ here.
  const digest = frontendDigest(fileURLToPath(new URL('../..', import.meta.url)));
  expect(digest).toMatch(/^[0-9a-f]{64}$/);

  await mockApi(page);
  await gotoDashboard(page);
  await page.keyboard.press('?');
  const about = page.getByTestId('about-versions');
  await expect(about).toContainText(`frontend build ${digest.slice(0, 12)}`);
  await expect(about.getByTitle(`sha256 of the frontend build inputs: ${digest}`)).toBeVisible();
});
