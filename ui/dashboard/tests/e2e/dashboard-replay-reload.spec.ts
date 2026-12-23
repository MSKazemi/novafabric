/**
 * Replay views across reload and Back: nothing read from a replay is kept in the
 * browser, a server that cannot be reached shows no earlier result, and no request
 * leaves the app's origin.
 *
 * "Offline" here means the API cannot be reached; the page's own files still come
 * from the preview server.
 */
import { test, expect, type Page } from '@playwright/test';
import { gotoDashboard, mockApi, nav } from './fixtures/dashboard';
import { watchNetwork } from './fixtures/network';

const RUN = 'run-001';
// Built from two pieces so that no key-shaped literal is committed.
const CANARY = 'sk-' + 'e2ecanary0000000000000000000';

const capsule = {
  run_id: RUN, capsule_path: `/capsules/${RUN}`, manifest: { run_id: RUN },
  trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
};

const replayability = {
  run_id: RUN, current: null, current_error: CANARY, recorded: null, recorded_state: 'absent',
  recorded_error: null, recorded_replays: [],
  dashboard_modes: { forensic: true, dry_run: true, semantic: true, exact: true, mocked: false, intervention: false },
};

const forensicResult = {
  ok: true,
  result: {
    replay_id: 'rp-reload-0001', replay_of_run_id: RUN, mode: 'forensic', status: 'success',
    start_time: '2026-07-22T10:00:00Z', end_time: '2026-07-22T10:00:01Z', duration_ms: 1000,
    policy_flags_used: [], env_warnings: [{ field: 'env', message: CANARY }],
    model_calls_mocked: 0, tool_calls_mocked: 0,
  },
};

const routes = {
  [`/api/runs/${RUN}`]: { body: capsule },
  [`/api/runs/${RUN}/replayability`]: { body: replayability },
  [`/api/runs/${RUN}/replay/forensic`]: { body: forensicResult },
};

/** Everything the page can keep across a reload, as one string. */
function keptByBrowser(page: Page): Promise<string> {
  return page.evaluate(async () => JSON.stringify([
    { ...localStorage }, { ...sessionStorage }, history.state, location.href, document.cookie,
    await caches.keys(), (await indexedDB.databases()).map((d) => d.name),
  ]));
}

test('a replay result is not restored by reload or Back, and nothing of it is kept', async ({ page, baseURL }) => {
  const log = await watchNetwork(page, new URL(baseURL!).origin);
  await mockApi(page, routes);
  let replayPosts = 0;
  page.on('request', (r) => { if (r.method() === 'POST' && r.url().includes('/replay/')) replayPosts += 1; });

  await gotoDashboard(page, `tab=runs&run=${RUN}`);
  const row = page.locator(`[data-run-row="${RUN}"]`).locator('xpath=..');
  await row.getByRole('button', { name: /^replay$/i }).click();
  const dialog = page.getByRole('dialog', { name: 'Run forensic replay' });
  await dialog.getByRole('button', { name: 'Run forensic replay', exact: true }).click();
  // Control: the canary is on screen, so its absence below means something.
  await expect(page.getByText(CANARY)).toBeVisible();
  expect(await keptByBrowser(page)).not.toContain(CANARY);

  const gone = async () => {
    await expect(nav(page)).toBeVisible();
    await expect(page.getByRole('tab', { name: 'Replay modes' })).toBeVisible();
    await expect(page.getByRole('tab', { name: 'Replay result' })).toHaveCount(0);
    await expect(page.getByText(CANARY)).toHaveCount(0);
    expect(await keptByBrowser(page)).not.toContain(CANARY);
  };

  await page.reload();
  await gone();

  await page.goto('/dashboard?tab=home');
  await page.goBack();
  await gone();

  expect(replayPosts, 'reload or Back started a replay again').toBe(1);
  expect(log.summary().external).toEqual([]);
});

test('reload with the server unreachable shows no earlier replay report', async ({ page, baseURL }) => {
  const log = await watchNetwork(page, new URL(baseURL!).origin);
  await mockApi(page, routes);
  await gotoDashboard(page, `tab=runs&run=${RUN}&view=replay-modes`);
  const report = page.getByRole('heading', { name: 'Recorded replays' });
  await expect(report).toBeVisible();
  await expect(page.getByText(CANARY)).toBeVisible();

  const unreachable = (url: URL) => url.pathname.startsWith('/api/');
  // Registered after mockApi, so it answers first.
  await page.route(unreachable, (route) => route.abort('connectionrefused'));
  await page.reload();
  await expect(page.getByText(/Could not reach the server at/)).toBeVisible();
  await expect(report).toHaveCount(0);
  await expect(page.getByText(CANARY)).toHaveCount(0);
  expect(await keptByBrowser(page)).not.toContain(CANARY);

  // The sign-in was kept: once the server answers again, the same address reads afresh.
  await page.unroute(unreachable);
  await page.reload();
  await expect(report).toBeVisible();
  await expect(page.getByText(CANARY)).toBeVisible();
  expect(log.summary().external).toEqual([]);
});
