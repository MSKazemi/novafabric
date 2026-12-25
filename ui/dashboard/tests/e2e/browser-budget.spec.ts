/**
 * Real-browser budgets for the embedded dashboard (issue #261, second slice).
 *
 * The first slice gated bundle bytes and bounded the DOM in jsdom, which lays
 * nothing out. This suite drives the production build in Chromium against a
 * mocked server holding 100,000 runs and a 5,000-event capsule, and checks
 * what a real browser holds:
 *
 * - the Runs list stays a window of rows while the user loads pages up to the
 *   500-run display limit and scrolls through all of them, at a desktop and a
 *   phone width;
 * - the Events view renders a page of rows, not the whole capsule;
 * - switching Runs → Registry → Runs repeatedly does not keep growing the JS
 *   heap, the DOM node count or the event-listener count (a tab that is not
 *   released on unmount grows all three once per visit).
 *
 * Every number with a budget is a count or a byte size, read from the live DOM or
 * through the DevTools Protocol after a forced garbage collection, so the same build
 * gives about the same numbers on any runner.
 * Budgets: `ui/dashboard/browser-budget.json`.
 *
 * The last test times three interactions on the same data: open a run, select an
 * event, change a filter. Those numbers belong to the machine that took them, so
 * they are written to the job summary with the machine and the browser, and have
 * no budget. What that test does not measure is in its own text (NOT_MEASURED).
 */
import { writeFileSync } from 'node:fs';
import { test, expect, type Page } from '@playwright/test';
import { summarize, type Sample } from '../live/perf-report';
import { gotoDashboard, mockApi, revealTab, tabButton } from './fixtures/dashboard';
import { EVENT_FLOOR_MS, instrument, machineFacts, timeAction, type Shown } from './fixtures/interaction';
import {
  BROWSER_BUDGET,
  expectNoVersionNotice,
  FAILED_EVERY,
  heapAfterGc,
  largeCapsule,
  localeNumber,
  mountedElements,
  openMetrics,
  reportAndCheck,
  routeRunSearch,
  settle,
} from './fixtures/scale';

const { fixture, budget } = BROWSER_BUDGET;
/** `LIVE_RUNS_MAX` in src/lib/boundedList.ts: the Runs list never holds more. */
const RUNS_DISPLAY_LIMIT = 500;
/** `EVENT_PAGE` in EventInspector.tsx. */
const EVENT_PAGE = 200;

test.skip(({ browserName }) => browserName !== 'chromium', 'reads Chromium DevTools Protocol metrics');

/** The Runs list's virtualized rows (RunList.tsx), not other lists on the page. */
const runRows = (page: Page) => page.locator('[data-index][class~="group/run"]');

const truncation = (page: Page, shown: number) =>
  page.getByText(new RegExp(`Showing ${localeNumber(shown)} of ~${localeNumber(fixture.serverRunTotal)}`)).first();

async function openRunsAtScale(page: Page): Promise<void> {
  await mockApi(page);
  await routeRunSearch(page, fixture.serverRunTotal, fixture.runPageSize);
  await gotoDashboard(page, 'tab=runs');
  await expect(page.getByRole('checkbox', { name: 'Select run run-000000 for comparison' })).toBeVisible();
  await expect(truncation(page, fixture.runPageSize)).toBeVisible();
}

/** Click "Load more" `times` times, waiting for each page to land. */
async function loadPages(page: Page, times: number): Promise<number> {
  let shown = fixture.runPageSize;
  const loadMore = page.getByRole('button', { name: 'Load more' });
  for (let i = 0; i < times && (await loadMore.count()) > 0; i++) {
    await loadMore.click();
    shown = Math.min(shown + fixture.runPageSize, RUNS_DISPLAY_LIMIT);
    await expect(truncation(page, shown)).toBeVisible();
  }
  return shown;
}

for (const viewport of [
  { width: 1440, height: 900 },
  { width: 1024, height: 900 },
  { width: 768, height: 900 },
  { width: 390, height: 844 },
]) {
  test(`Runs list at ${fixture.serverRunTotal.toLocaleString('en-US')} runs stays a window of rows (${viewport.width}x${viewport.height})`, async ({ page }, testInfo) => {
    test.setTimeout(120_000);
    await page.setViewportSize(viewport);
    await openRunsAtScale(page);

    // Load every page the list accepts. The list stops at its display limit and says so.
    const shown = await loadPages(page, 2 * Math.ceil(RUNS_DISPLAY_LIMIT / fixture.runPageSize));
    expect(shown).toBe(RUNS_DISPLAY_LIMIT);
    await expect(page.getByText(new RegExp(`Showing the latest ${RUNS_DISPLAY_LIMIT} runs \\(display limit\\)`)).first()).toBeVisible();
    await expect(page.getByRole('button', { name: 'Load more' })).toHaveCount(0);

    // Scroll the list from top to bottom one viewport at a time; keep the largest counts seen.
    const scroller = await runRows(page).first().evaluateHandle((row) => row.parentElement!.parentElement!);
    let maxRows = 0;
    let maxElements = 0;
    for (let step = 0; step < 1_000; step++) {
      await settle(page);
      maxRows = Math.max(maxRows, await runRows(page).count());
      maxElements = Math.max(maxElements, await mountedElements(page));
      const atBottom = await scroller.evaluate((el: Element) => {
        const box = el as HTMLElement;
        if (box.scrollTop + box.clientHeight >= box.scrollHeight - 1) return true;
        box.scrollTop += box.clientHeight;
        return false;
      });
      if (atBottom) break;
    }
    // The scroll really reached the last loaded run (else the maxima above prove nothing).
    await expect(page.locator(`[data-index="${RUNS_DISPLAY_LIMIT - 1}"]`)).toBeAttached();
    expect(maxRows).toBeGreaterThan(0);

    await expectNoVersionNotice(page);
    const cdp = await openMetrics(page);
    const heap = await heapAfterGc(cdp);
    await cdp.detach();

    await reportAndCheck(testInfo, [
      { metric: 'runsList.maxMountedRunRows', value: maxRows, budget: budget.runsList.maxMountedRunRows, unit: 'rows' },
      { metric: 'runsList.maxMountedElements', value: maxElements, budget: budget.runsList.maxMountedElements, unit: 'elements' },
      { metric: 'runsList.jsHeapUsedBytes', value: heap.heapUsed, budget: budget.runsList.jsHeapUsedBytes, unit: 'bytes' },
    ]);
  });
}

test(`Events view renders a page of a ${fixture.eventsInOneCapsule.toLocaleString('en-US')}-event capsule, not all of it`, async ({ page }, testInfo) => {
  test.setTimeout(120_000);
  const runId = 'run-000000';
  await mockApi(page, {
    [`/api/runs/${runId}`]: { body: largeCapsule(runId, fixture.eventsInOneCapsule) },
  });
  await routeRunSearch(page, fixture.serverRunTotal, fixture.runPageSize);
  await gotoDashboard(page, `tab=runs&run=${runId}&view=events`);

  const list = page.getByRole('listbox', { name: 'Run events in recorded order' });
  await expect(list.getByRole('option')).toHaveCount(EVENT_PAGE);
  await expect(page.getByTestId('event-window')).toContainText(
    new RegExp(`Showing ${EVENT_PAGE} of ${localeNumber(fixture.eventsInOneCapsule)} events`),
  );

  await page.getByRole('button', { name: `Show ${EVENT_PAGE} more` }).click();
  await expect(list.getByRole('option')).toHaveCount(2 * EVENT_PAGE);
  await settle(page);

  await expectNoVersionNotice(page);
  const rows = await list.getByRole('option').count();
  const elements = await mountedElements(page);
  const cdp = await openMetrics(page);
  const heap = await heapAfterGc(cdp);
  await cdp.detach();

  await reportAndCheck(testInfo, [
    { metric: 'eventsView.maxRenderedEventRows', value: rows, budget: budget.eventsView.maxRenderedEventRows, unit: 'rows' },
    { metric: 'eventsView.maxMountedElements', value: elements, budget: budget.eventsView.maxMountedElements, unit: 'elements' },
    { metric: 'eventsView.jsHeapUsedBytes', value: heap.heapUsed, budget: budget.eventsView.jsHeapUsedBytes, unit: 'bytes' },
  ]);
});

test('switching Runs -> Registry -> Runs does not keep growing the heap, DOM nodes or listeners', async ({ page }, testInfo) => {
  test.setTimeout(240_000);
  await openRunsAtScale(page);

  const cycle = async () => {
    await revealTab(page, 'Registry');
    await tabButton(page, 'Registry').click();
    await expect(tabButton(page, 'Registry')).toHaveAttribute('aria-current', 'page');
    await expect(runRows(page)).toHaveCount(0);
    await revealTab(page, 'Runs');
    await tabButton(page, 'Runs').click();
    await expect(tabButton(page, 'Runs')).toHaveAttribute('aria-current', 'page');
    await expect(page.getByRole('checkbox', { name: 'Select run run-000000 for comparison' })).toBeVisible();
    await loadPages(page, 3);
    await settle(page);
  };

  const cdp = await openMetrics(page);
  // Warm-up: every lazy chunk both tabs need is loaded and parsed before the first reading.
  for (let i = 0; i < 2; i++) await cycle();
  await expectNoVersionNotice(page);
  const before = await heapAfterGc(cdp);
  for (let i = 0; i < fixture.navigationCycles; i++) await cycle();
  const after = await heapAfterGc(cdp);
  await cdp.detach();

  const nav = budget.navigation;
  await reportAndCheck(testInfo, [
    { metric: 'navigation.jsHeapUsedBytes', value: after.heapUsed, budget: nav.jsHeapUsedBytes, unit: 'bytes' },
    { metric: 'navigation.jsHeapGrowthBytes', value: after.heapUsed - before.heapUsed, budget: nav.jsHeapGrowthBytes, unit: 'bytes' },
    { metric: 'navigation.domNodeGrowth', value: after.nodes - before.nodes, budget: nav.domNodeGrowth, unit: 'nodes' },
    { metric: 'navigation.jsEventListenerGrowth', value: after.listeners - before.listeners, budget: nav.jsEventListenerGrowth, unit: 'listeners' },
  ]);
});

// ── Times, without a budget ───────────────────────────────────────────────

/** The same variable as `npm run test:perf`; the default is in browser-budget.json. */
const REPEATS = Number(process.env.NOVA_PERF_REPEATS || fixture.interactionRepeats);

const NOT_MEASURED = [
  'a real server: every answer is a mock given at once, so no database, disk or network time is in these numbers '
    + '(`npm run test:perf` measures against a real `nova serve`)',
  'frame rate, or how smooth scrolling is',
  'other browsers, other widths, a slower computer or a real network',
];

/**
 * Tagged, so that playwright.gates.config.ts runs it alone, after the other tests: they
 * would share the processor with it. It fails when an interaction cannot be measured,
 * never because one was slow.
 */
test('time to open a run, select an event and change a filter', { tag: '@timing' }, async ({ page, browser }, testInfo) => {
  test.setTimeout(10 * 60_000);
  if (!Number.isInteger(REPEATS) || REPEATS < 1) throw new Error('NOVA_PERF_REPEATS must be a positive whole number');
  const runId = 'run-000001';
  const events = fixture.eventsInOneCapsule;
  const runs = fixture.serverRunTotal.toLocaleString('en-US');
  await instrument(page);
  await mockApi(page, { [`/api/runs/${runId}`]: { body: largeCapsule(runId, events) } });
  await routeRunSearch(page, fixture.serverRunTotal, fixture.runPageSize, { failures: true });

  const samples: Sample[] = [];
  const time = async (name: string, act: () => Promise<void>, shown: Shown) => {
    // A result that is on the page already would be "shown" at once.
    await expect(page.locator(shown.css)).toHaveCount(0);
    const { delay, longestTask, untilShown } = await timeAction(page, name, act, shown);
    if (untilShown === null) throw new Error(`${name}: no result was named`);
    for (const [what, value] of [['until shown', untilShown], ['delay', delay], ['longest task', longestTask]] as const) {
      samples.push({ metric: `${name}: ${what}`, unit: 'ms', worse: 'higher', value });
    }
  };

  for (let n = 0; n < REPEATS; n++) {
    await gotoDashboard(page, 'tab=runs');
    await expect(truncation(page, fixture.runPageSize)).toBeVisible();
    await expectNoVersionNotice(page);
    await time(`Open a run (${events} events, from a list of ${runs} runs)`,
      () => page.locator(`[data-run-row="${runId}"]`).click(), { css: 'header h2.font-mono' });
    await expect(page.locator('header h2.font-mono')).toHaveText(runId);

    await page.getByRole('tablist', { name: 'Run detail view' }).getByRole('tab', { name: 'Events', exact: true }).click();
    const option = '[role="listbox"][aria-label="Run events in recorded order"] [role="option"][aria-posinset="9"]';
    await time(`Select an event (of ${events})`, () => page.locator(option).click(), { css: `${option}[aria-selected="true"]` });

    await gotoDashboard(page, 'tab=runs');
    await expect(truncation(page, fixture.runPageSize)).toBeVisible();
    // The second failed run is the second row only once the list holds failed runs alone.
    await time(`Change the status filter (${runs} runs)`,
      () => page.getByRole('group', { name: 'Run status' }).getByRole('button', { name: 'failure', exact: true }).click(),
      { css: `[data-index="1"] [data-run-row="run-${String(FAILED_EVERY).padStart(6, '0')}"]` });
  }

  const body = JSON.stringify({
    format: 'interaction-times/1',
    test: testInfo.titlePath.join(' › '),
    measuredAt: new Date().toISOString(),
    machine: { ...machineFacts(), browser: `Chromium ${browser.version()}`, viewport: page.viewportSize(), workers: testInfo.config.workers },
    notes: [
      '"until shown" is the time from the click to the first frame with the result; "delay" is from the click to the next paint',
      `"delay" is never below ${EVENT_FLOOR_MS} ms and rounded to 8 ms (Event Timing API); "longest task" is 0 when no task reached 50 ms`,
      'with fewer than 20 samples the p95 is the worst one',
    ],
    notMeasured: NOT_MEASURED,
    metrics: summarize(samples),
  }, null, 2);
  await testInfo.attach('interaction-times', { body, contentType: 'application/json' });
  writeFileSync(testInfo.outputPath('interaction-times.json'), body);
  console.log(`interaction-times ${body}`);
});
