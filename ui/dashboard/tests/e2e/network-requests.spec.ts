/**
 * The dashboard makes no request outside its own origin (issue #261).
 *
 * `nova serve` ships the dashboard and "nothing the dashboard does requires
 * internet access" (docs/dashboard.md). This suite checks that in Chromium:
 * every request the page makes while it boots, opens each of the 30 tabs, and
 * pages through a 100,000-run Runs list goes to the origin it was loaded from
 * (or is a `data:` / `blob:` URL). The classifier is `fixtures/network.ts`;
 * its rules are unit-tested without a browser in
 * `tests/unit/network-requests.test.ts`.
 *
 * Counts only, no wall-clock times. The number of requests and API calls per
 * scenario is attached to each test as `network-requests` and printed to the
 * log, but it has NO budget yet: a request budget needs a measured baseline on
 * the CI runner first (NOT_RUN, see docs/dashboard.md). The server is mocked
 * with route interception, so these counts say nothing about a real server.
 */
import { test, expect, type Page, type TestInfo } from '@playwright/test';
import { gotoDashboard, mockApi } from './fixtures/dashboard';
import { DASHBOARD_TAB_IDS, watchNetwork, type NetworkLog } from './fixtures/network';
import { BROWSER_BUDGET, localeNumber, routeRunSearch } from './fixtures/scale';

const { fixture } = BROWSER_BUDGET;
/** "Load more" clicks in the paging scenario. */
const LOAD_MORE_CLICKS = 4;

test.skip(({ browserName }) => browserName !== 'chromium', 'blocks and counts requests through Chromium routing');

/** Attach the counts (and print them), without any budget. */
async function report(testInfo: TestInfo, scenario: string, log: NetworkLog): Promise<void> {
  const body = JSON.stringify(
    { test: testInfo.titlePath.join(' › '), scenario, budget: 'NOT_RUN: no baseline yet', ...log.summary() },
    null,
    2,
  );
  await testInfo.attach('network-requests', { body, contentType: 'application/json' });
  console.log(`network-requests ${body}`);
}

/** Wait until the page has made no request for a moment, so lazy chunks are counted. */
const quiet = (page: Page) => page.waitForLoadState('networkidle');

test('boot and every tab make no request outside the app origin', async ({ page, baseURL }, testInfo) => {
  test.setTimeout(180_000);
  const log = await watchNetwork(page, new URL(baseURL!).origin);
  await mockApi(page);

  await gotoDashboard(page, 'tab=home');
  await quiet(page);
  expect(log.summary().app, 'the boot made no same-origin request, so nothing was measured').toBeGreaterThan(0);
  expect(log.summary().api, 'the boot made no API call, so the mocked server was never reached').toBeGreaterThan(0);

  for (const tab of DASHBOARD_TAB_IDS) {
    await gotoDashboard(page, `tab=${tab}`);
    await quiet(page);
    expect(log.summary().external, `after opening the ${tab} tab`).toEqual([]);
  }

  await report(testInfo, `boot + ${DASHBOARD_TAB_IDS.length} tabs, one page load each`, log);
  expect(log.summary().external).toEqual([]);
});

test(`paging through ${fixture.serverRunTotal.toLocaleString('en-US')} runs makes no request outside the app origin`, async ({ page, baseURL }, testInfo) => {
  test.setTimeout(120_000);
  const log = await watchNetwork(page, new URL(baseURL!).origin);
  await mockApi(page);
  await routeRunSearch(page, fixture.serverRunTotal, fixture.runPageSize);

  await gotoDashboard(page, 'tab=runs');
  await expect(page.getByRole('checkbox', { name: 'Select run run-000000 for comparison' })).toBeVisible();
  const loadMore = page.getByRole('button', { name: 'Load more' });
  let shown = fixture.runPageSize;
  for (let i = 0; i < LOAD_MORE_CLICKS; i++) {
    await loadMore.click();
    shown += fixture.runPageSize;
    await expect(
      page.getByText(new RegExp(`Showing ${localeNumber(shown)} of ~${localeNumber(fixture.serverRunTotal)}`)).first(),
    ).toBeVisible();
  }
  await quiet(page);

  await report(testInfo, `Runs list, first page and ${LOAD_MORE_CLICKS} Load more clicks`, log);
  expect(log.summary().api, 'the list made no API call').toBeGreaterThan(0);
  expect(log.summary().external).toEqual([]);
});

test('control: a request to another origin is counted and blocked', async ({ page, baseURL }) => {
  const log = await watchNetwork(page, new URL(baseURL!).origin);
  await mockApi(page);
  await gotoDashboard(page, 'tab=home');
  await quiet(page);
  expect(log.summary().external).toEqual([]);

  // `.invalid` never resolves (RFC 2606) and the gate aborts it anyway: nothing leaves the machine.
  const outcome = await page.evaluate(() =>
    fetch('https://probe.example.invalid/beacon?token=secret').then(
      () => 'reached',
      () => 'blocked',
    ),
  );
  expect(outcome).toBe('blocked');
  // Counted, with the query string (which may hold a token) left out of the report.
  expect(log.summary().external).toEqual(['https://probe.example.invalid/beacon']);
});
