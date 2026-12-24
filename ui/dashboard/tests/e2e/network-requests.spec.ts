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
 * It also budgets how many requests three scenarios make, so a duplicate
 * fetch, a fetch per row or a new poll on load fails the gate: the Home boot,
 * one page load of each tab, and "Load more" on the Runs list. Counts only, no
 * wall-clock times; budgets in `ui/dashboard/browser-budget.json` (`network`).
 * The server is mocked with route interception, so these counts say nothing
 * about a real server. The run stream's requests are left out of the budgeted
 * counts: the mock serves no stream, so the dashboard retries it on a backoff
 * and their number depends on how long the test takes
 * (run-stream-backoff.spec.ts covers the backoff).
 */
import { test, expect, type Page } from '@playwright/test';
import { gotoDashboard, mockApi, RUNS_LIST } from './fixtures/dashboard';
import { DASHBOARD_TAB_IDS, watchNetwork, type NetworkLog } from './fixtures/network';
import { BROWSER_BUDGET, localeNumber, reportAndCheck, routeRunSearch } from './fixtures/scale';

const { fixture, budget } = BROWSER_BUDGET;
/** "Load more" clicks in the paging scenario. */
const LOAD_MORE_CLICKS = 4;

test.skip(({ browserName }) => browserName !== 'chromium', 'blocks and counts requests through Chromium routing');

const STREAM_PATHS = ['/api/stream-ticket', '/api/runs/stream'];

/** Count the run stream's requests, which the budgets leave out (see above). */
function watchStream(page: Page): { count: number } {
  const stream = { count: 0 };
  page.on('request', (request) => {
    if (STREAM_PATHS.includes(new URL(request.url()).pathname)) stream.count += 1;
  });
  return stream;
}

/** Wait until the page has made no request for a moment, so lazy chunks are counted. */
const quiet = (page: Page) => page.waitForLoadState('networkidle');

/** The most runs the server gives at once, and what the Policy view's suggestions ask for. */
const RUNS_PER_REQUEST = 500;

test('boot and every tab make no request outside the app origin, and none reads every run', async ({ page, baseURL }, testInfo) => {
  test.setTimeout(180_000);
  const log = await watchNetwork(page, new URL(baseURL!).origin);
  // A store with far more runs than any page, on both list routes: a view that wanted them
  // all would ask for a large page or for the next one.
  await mockApi(page, { '/api/runs': { body: { ...RUNS_LIST, total: fixture.serverRunTotal, has_more: true } } });
  await routeRunSearch(page, fixture.serverRunTotal, fixture.runPageSize);
  let runLists = 0;
  const everyRun: string[] = [];
  page.on('request', (request) => {
    const { pathname, search, searchParams } = new URL(request.url());
    if (pathname !== '/api/runs' && pathname !== '/api/runs/search') return;
    runLists += 1;
    const next = Number(searchParams.get('offset') ?? '0') > 0 || searchParams.has('cursor');
    if (next || Number(searchParams.get('limit') ?? '0') > RUNS_PER_REQUEST) everyRun.push(`${pathname}${search}`);
  });
  const stream = watchStream(page);

  await gotoDashboard(page, 'tab=home');
  await quiet(page);
  const boot = log.summary();
  const bootStream = stream.count;
  expect(boot.app, 'the boot made no same-origin request, so nothing was measured').toBeGreaterThan(0);
  expect(boot.api, 'the boot made no API call, so the mocked server was never reached').toBeGreaterThan(0);
  expect(boot.external, 'during the boot').toEqual([]);

  const perTab: Record<string, number> = {};
  for (const tab of DASHBOARD_TAB_IDS) {
    log.reset();
    stream.count = 0;
    await gotoDashboard(page, `tab=${tab}`);
    await quiet(page);
    expect(log.summary().external, `after opening the ${tab} tab`).toEqual([]);
    perTab[tab] = log.summary().api - stream.count;
  }

  expect(runLists, 'no view listed runs, so nothing was checked').toBeGreaterThan(DASHBOARD_TAB_IDS.length);
  expect(everyRun, 'requests for a large page or for a next page nobody asked for').toEqual([]);

  // Named per tab in the log, so a sweep over budget says which tab grew.
  console.log(`network-requests API calls per tab ${JSON.stringify(perTab)}`);
  const calls = Object.values(perTab);
  const b = budget.network;
  await reportAndCheck(testInfo, [
    { metric: 'network.bootApiCalls', value: boot.api - bootStream, budget: b.bootApiCalls, unit: 'requests' },
    { metric: 'network.bootAppRequests', value: boot.app - bootStream, budget: b.bootAppRequests, unit: 'requests' },
    { metric: 'network.maxApiCallsPerTab', value: Math.max(...calls), budget: b.maxApiCallsPerTab, unit: 'requests' },
    { metric: 'network.allTabsApiCalls', value: calls.reduce((x, y) => x + y, 0), budget: b.allTabsApiCalls, unit: 'requests' },
  ]);
});

test(`paging through ${fixture.serverRunTotal.toLocaleString('en-US')} runs makes no request outside the app origin`, async ({ page, baseURL }, testInfo) => {
  test.setTimeout(120_000);
  const log = await watchNetwork(page, new URL(baseURL!).origin);
  await mockApi(page);
  await routeRunSearch(page, fixture.serverRunTotal, fixture.runPageSize);
  const stream = watchStream(page);

  await gotoDashboard(page, 'tab=runs');
  await expect(page.getByRole('checkbox', { name: 'Select run run-000000 for comparison' })).toBeVisible();
  await quiet(page);
  log.reset();
  stream.count = 0;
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

  expect(log.summary().api, 'Load more made no API call').toBeGreaterThanOrEqual(LOAD_MORE_CLICKS);
  expect(log.summary().external).toEqual([]);
  await reportAndCheck(testInfo, [
    {
      metric: 'network.loadMoreApiCalls',
      value: log.summary().api - stream.count,
      budget: budget.network.loadMoreApiCalls,
      unit: 'requests',
    },
  ]);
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
