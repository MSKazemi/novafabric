/**
 * Dashboard performance measurement against a real `nova serve` (issue #261): interaction
 * delay (INP), frame rate, bytes and requests per view, and memory after view changes.
 *
 *   npm run test:perf          (playwright.perf.config.ts; no CI job runs it)
 *
 * It prints one table and writes `test-results/perf/dashboard-perf.json` with every sample
 * and the machine's facts. No number is compared with a pass mark. The run fails only when
 * something could not be measured; that metric is then listed as NOT_RUN.
 *
 * How each number is taken:
 * - Input is real browser input (mouse and keyboard events through the DevTools Protocol),
 *   never `element.click()`: only trusted events have an interaction id.
 * - "delay" is the slowest interaction of one user action, from the Event Timing API, the
 *   source of INP. It ends at the next paint, so it does not include waiting for the server.
 * - "until shown" is the time from that last input to the first frame with the result on the
 *   page, so it does include the server and the network (loopback).
 * - Frame rate is `requestAnimationFrame` while the mouse wheel or a drag moves the view: how
 *   often the main thread can draw. Compositor-only scrolling can look smoother than that.
 * - Bytes are what the DevTools Protocol reports as received, headers included. "cold" is a
 *   new browser context, "warm" a second visit in the same one. Requests answered from the
 *   browser's cache are not counted. The run stream and other open streams are not either.
 *
 * A part of it: `-g "interactions|report"` runs that test and the report, which lists the other
 * parts as NOT_RUN. `--repeat-each=3` measures three times, each time on a new store and a new
 * server; the second and the third report then also print how far the runs so far are apart.
 *
 * Sizes: NOVA_PERF_RUNS (100000), NOVA_PERF_GRAPH_NODES ("1000,10000"), NOVA_PERF_REPEATS (20).
 * The store comes from scripts/seed_dashboard_perf_store.py.
 */
import { spawnSync } from 'node:child_process';
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test, expect, type Browser, type BrowserContext, type Locator, type Page, type Request, type TestInfo } from '@playwright/test';
import { revealTab, tabButton } from '../e2e/fixtures/dashboard';
import {
  EVENT_FLOOR_MS, firstFrameWith, instrument, machineFacts, STEP_TIMEOUT, timeAction,
  type PerfWindow, type Shown,
} from '../e2e/fixtures/interaction';
import { heapAfterGc, openMetrics, settle } from '../e2e/fixtures/scale';
import {
  frameStats, missingMetrics, RequestLedger, spread, spreadTable, summarize, toTable,
  type NotRun, type Sample, type Summary, type Worse,
} from './perf-report';
import { seedConnection, skipReason, startServer, type LiveServer } from './serve-fixture';

const REPO = resolve(fileURLToPath(new URL('.', import.meta.url)), '../../../..');

function sizes(name: string, fallback: string): number[] {
  const raw = process.env[name] || fallback;
  const out = raw.split(',').map(Number);
  if (out.some((n) => !Number.isInteger(n) || n < 1)) throw new Error(`${name} must be positive whole numbers, got "${raw}"`);
  return out;
}
const [RUNS] = sizes('NOVA_PERF_RUNS', '100000');
const GRAPHS = sizes('NOVA_PERF_GRAPH_NODES', '1000,10000');
const [REPEATS] = sizes('NOVA_PERF_REPEATS', '20');
/** Slower scenarios repeat less; their n is in the report. */
const SCROLL_REPEATS = Math.max(1, Math.ceil(REPEATS / 2));
const NETWORK_REPEATS = Math.max(1, Math.ceil(REPEATS / 4));
const MEMORY_REPEATS = Math.max(1, Math.ceil(REPEATS / 4));
const VIEW_CHANGES = 20;
/** As in browser-budget.json's fixture. */
const EVENTS = 5_000;
const LINEAGE_NODES = 10_000;
const VIEWPORT = { width: 1440, height: 900 };
/** The server lays the graph out in Python; a size it cannot finish in this time is NOT_RUN. */
const GRAPH_READY_TIMEOUT = 15 * 60_000;

if (RUNS < 1_000) throw new Error('NOVA_PERF_RUNS must be at least 1000: the scenarios scroll 500 rows and search older runs');

test.use({
  viewport: VIEWPORT,
  // Headless Chromium has no GPU: SwiftShader gives the topology viewer a WebGL context.
  launchOptions: { args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] },
});

// ── What is recorded ──────────────────────────────────────────────────────
// Kept in a file, not in memory: Playwright starts a new worker after a failed test.

type Line =
  | { sample: Sample }
  | { failure: { where: string; error: string } }
  | { notRun: NotRun }
  | { part: string }
  | { fact: Record<string, unknown> };

/** With `--repeat-each`, every repeat after the first has files of its own: `-run2`, `-run3`. */
const suffix = (index: number) => (index === 0 ? '' : `-run${index + 1}`);
const rawFile = (info: TestInfo) => join(info.project.outputDir, `dashboard-perf${suffix(info.repeatEachIndex)}.jsonl`);
const reportFile = (info: TestInfo, index = info.repeatEachIndex) => join(info.project.outputDir, `dashboard-perf${suffix(index)}.json`);
function write(info: TestInfo, line: Line): void {
  mkdirSync(info.project.outputDir, { recursive: true });
  appendFileSync(rawFile(info), `${JSON.stringify(line)}\n`);
}
const record = (info: TestInfo, metric: string, unit: string, value: number, worse: Worse = 'higher') =>
  write(info, { sample: { metric, unit, worse, value } });

/**
 * Run `body` `times` times. A failure is recorded and the next repeat starts on a fresh page;
 * three in a row end the scenario, since the rest would only fail the same way.
 */
async function repeat(info: TestInfo, where: string, times: number, body: (n: number) => Promise<void>): Promise<void> {
  let inARow = 0;
  for (let n = 0; n < times && inARow < 3; n++) {
    try {
      await body(n);
      inARow = 0;
    } catch (e) {
      inARow += 1;
      write(info, { failure: { where: `${where}, repeat ${n + 1}`, error: String(e).split('\n').slice(0, 4).join(' ').slice(0, 1_000) } });
    }
  }
}

// ── In the page ───────────────────────────────────────────────────────────

/**
 * One user action: `act` sends real input, `shown` is its result. Records the interaction's
 * delay, the longest main-thread task until the result, and the time until the result.
 */
async function action(info: TestInfo, page: Page, name: string, act: () => Promise<void>, shown?: Shown): Promise<void> {
  const { delay, longestTask, untilShown } = await timeAction(page, name, act, shown);
  record(info, `${name}: delay`, 'ms', delay);
  record(info, `${name}: longest task`, 'ms', longestTask);
  if (untilShown !== null) record(info, `${name}: until shown`, 'ms', untilShown);
}

/** Frame rate while `move` moves the view; `position` must differ afterwards. */
async function frames(info: TestInfo, page: Page, name: string, move: () => Promise<void>, position: () => Promise<string>): Promise<void> {
  await settle(page);
  const from = await position();
  await page.evaluate(() => {
    const { __perf: perf } = window as unknown as PerfWindow;
    perf.frames = [];
    perf.recording = true;
    const tick = (t: number) => {
      if (!perf.recording) return;
      perf.frames.push(t);
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
  await move();
  const stamps = await page.evaluate(() => {
    const { __perf: perf } = window as unknown as PerfWindow;
    perf.recording = false;
    return perf.frames;
  });
  if ((await position()) === from) throw new Error(`${name}: the view did not move`);
  const stats = frameStats(stamps);
  record(info, `${name}: frame rate`, 'fps', stats.fps, 'lower');
  record(info, `${name}: p95 frame`, 'ms', stats.p95FrameMs);
  record(info, `${name}: longest frame`, 'ms', stats.longestFrameMs);
}

/**
 * A point on the screen where the mouse hits an element matching `css`, not one drawn over it.
 * With `empty`, not one inside it either: a drag that starts on a node moves the node.
 */
async function pointOn(page: Page, css: string, empty = false): Promise<{ x: number; y: number }> {
  const point = await page.evaluate(([selector, bare]) => {
    for (const el of document.querySelectorAll(selector)) {
      const box = el.getBoundingClientRect();
      for (const down of [0.5, 0.3, 0.7, 0.1, 0.9]) {
        for (const across of [0.5, 0.3, 0.7, 0.1, 0.9]) {
          const x = box.left + box.width * across;
          const y = box.top + box.height * down;
          const hit = document.elementFromPoint(x, y);
          if ((bare ? hit : hit?.closest(selector)) === el) return { x, y };
        }
      }
    }
    return null;
  }, [css, empty] as const);
  if (!point) throw new Error(`nothing on the screen to click or drag: ${css}`);
  return point;
}

/** Drag back and forth for about three seconds, from a point of the element matching `css` (see `pointOn`). */
async function drag(page: Page, css: string, empty: boolean): Promise<void> {
  const { x, y } = await pointOn(page, css, empty);
  await page.mouse.move(x, y);
  await page.mouse.down();
  // Ends away from where it started, so that the caller can tell that the view moved.
  for (let i = 1; i <= 170; i++) {
    await page.mouse.move(x + 150 * Math.sin(i / 20) + 40, y + 60 * Math.sin(i / 11) + 20);
    await page.waitForTimeout(12);
  }
  await page.mouse.up();
}

// ── Requests ──────────────────────────────────────────────────────────────

interface Traffic {
  requests: number;
  bytes: number;
}

/** The address as the DevTools Protocol gives it: without the fragment. */
const address = (r: Request) => r.url().split('#')[0];

/** Bytes received for a request that has ended, headers included; 0 when it failed or came from the cache. */
async function received(r: Request): Promise<number> {
  if (r.failure() !== null) return 0;
  const { responseHeadersSize, responseBodySize } = await r.sizes();
  return Math.max(0, responseHeadersSize + responseBodySize);
}

/** Count what the page receives from now on. `quiet` waits until one second passes without traffic. */
async function traffic(page: Page): Promise<{ quiet: () => Promise<Traffic> }> {
  const cdp = await page.context().newCDPSession(page);
  const ledger = new RequestLedger();
  let last = Date.now();
  // The script of a web worker starts in the page's DevTools session and ends in the worker's,
  // which this one does not hear. Playwright listens to both.
  const seen = new Map<string, { running: number; ended?: Request }>();
  page.on('request', (r) => {
    const of = seen.get(address(r)) ?? { running: 0 };
    seen.set(address(r), { ...of, running: of.running + 1 });
  });
  const ended = (r: Request) => seen.set(address(r), { running: (seen.get(address(r))?.running ?? 1) - 1, ended: r });
  page.on('requestfinished', ended);
  page.on('requestfailed', ended);
  await cdp.send('Network.enable');
  cdp.on('Network.requestWillBeSent', (e) => {
    if (!/^https?:/.test(e.request.url)) return;
    last = Date.now();
    if (e.redirectResponse) ledger.redirected(e.redirectResponse.encodedDataLength);
    if (e.type !== 'EventSource') ledger.started(e.requestId, e.request.url);
  });
  cdp.on('Network.requestServedFromCache', (e) => ledger.fromCache(e.requestId));
  cdp.on('Network.responseReceived', (e) => {
    if (e.response.fromDiskCache || e.response.fromPrefetchCache) ledger.fromCache(e.requestId);
    // The dashboard reads its run stream with fetch(), which has no request type of its own.
    if (e.response.mimeType === 'text/event-stream') ledger.isStream(e.requestId);
  });
  const end = (id: string, received: number) => { if (ledger.ended(id, received)) last = Date.now(); };
  cdp.on('Network.loadingFinished', (e) => end(e.requestId, e.encodedDataLength));
  cdp.on('Network.loadingFailed', (e) => end(e.requestId, 0));
  return {
    quiet: async () => {
      const until = Date.now() + STEP_TIMEOUT;
      while (ledger.openUrls().length > 0 || Date.now() - last < 1_000) {
        if (Date.now() > until) throw new Error(`the page was still loading after ${STEP_TIMEOUT} ms (open requests: ${ledger.openUrls().join(', ') || 'none'})`);
        await page.waitForTimeout(100);
        if (Date.now() - last < 1_000) continue;
        for (const url of ledger.openUrls()) {
          const its = seen.get(url);
          if (its?.running === 0 && its.ended) ledger.endedElsewhere(url, await received(its.ended));
        }
      }
      await cdp.detach();
      return { requests: ledger.requests, bytes: ledger.bytes };
    },
  };
}

// ── Pages ─────────────────────────────────────────────────────────────────

const LARGE = 'perf-large-a';
const LARGE_B = 'perf-large-b';
const SMALL = 'perf-small-00';
const ROW: Shown = { css: '[data-run-row]' };
const EVENT_OPTION = '[role="listbox"][aria-label="Run events in recorded order"] [role="option"]';
const DIFF: Shown = { css: '[data-testid="aligned-diff"]' };
const row = (id: string): Shown => ({ css: `[data-run-row="${id}"]` });
const opened = (id: string): Shown => ({ css: 'header h2', text: id });

const VIEWS: Array<{ name: string; query: string; shown: Shown }> = [
  { name: 'Home', query: '', shown: { css: 'main', text: 'Recent Activity' } },
  { name: 'Runs', query: 'tab=runs', shown: ROW },
  { name: `Run (${EVENTS} calls)`, query: `tab=runs&run=${LARGE}`, shown: opened(LARGE) },
  { name: `Trace (${EVENTS} calls)`, query: `tab=runs&run=${LARGE}&view=trace`, shown: { css: '[id^="trace-row-"]' } },
  { name: `Diff (${EVENTS} calls)`, query: `tab=diff&run_a=${LARGE}&run_b=${LARGE_B}`, shown: DIFF },
  { name: 'Lineage', query: 'tab=lineage', shown: { css: '[data-testid="lineage-shown-summary"]' } },
];

async function newPage(context: BrowserContext, server: LiveServer): Promise<Page> {
  const page = await context.newPage();
  await seedConnection(page, server);
  await instrument(page);
  return page;
}

/** A page in a context of its own, closed afterwards: no repeat sees another one's state. */
async function onNewPage(browser: Browser, server: LiveServer, body: (page: Page) => Promise<void>): Promise<void> {
  const context = await browser.newContext({ viewport: VIEWPORT });
  try {
    await body(await newPage(context, server));
  } finally {
    await context.close();
  }
}

async function open(page: Page, server: LiveServer, query: string, shown: Shown): Promise<void> {
  await page.goto(`${server.base}/dashboard${query ? `?${query}` : ''}`);
  await firstFrameWith(page, shown);
}

/** Seed the server's home with the script that this measurement ships with. */
function seeded(args: Record<string, number>) {
  return ({ python, home, env }: { python: string; home: string; env: NodeJS.ProcessEnv }) => {
    const flags = Object.entries(args).flatMap(([k, v]) => [`--${k}`, String(v)]);
    const done = spawnSync(python, [join(REPO, 'scripts/seed_dashboard_perf_store.py'), '--home', home, ...flags], {
      env, encoding: 'utf8', timeout: 10 * 60_000,
    });
    if (done.status !== 0) throw new Error(`seeding failed: ${done.stdout}\n${done.stderr}`);
  };
}

function requireBrowser(): void {
  // Asked for by name, so a missing browser or server is an error here and never a skip.
  const reason = skipReason();
  if (reason !== null) throw new Error(`the dashboard cannot be measured here: ${reason}`);
}

const ACTIONS = {
  search: 'Runs: type a search and press Enter',
  status: 'Runs: press the "failure" filter',
  openSmall: 'Open a run (30 calls)',
  openLarge: `Open a run (${EVENTS} calls)`,
  trace: `Trace: open the tab (${EVENTS} calls)`,
  traceRow: `Trace: select a call (${EVENTS} calls)`,
  events: `Events: open the tab (${EVENTS} calls)`,
  eventRow: `Events: select an event (${EVENTS} calls)`,
  diff: `Diff: compare two runs (${EVENTS} calls each)`,
  diffNext: 'Diff: press "Next difference"',
  lineageMore: `Lineage: press "Show more" (${LINEAGE_NODES} nodes loaded)`,
  lineageNode: 'Lineage: click a node',
  lineageTable: 'Lineage: switch to the table',
};
const GRAPH = '[aria-label="Agent topology graph"]';
const graphName = (nodes: number) => `Topology (${nodes} nodes)`;
const SCROLL_RUNS = 'Scroll the Runs list (500 rows)';
const PAN_LINEAGE = 'Pan the lineage graph (240 nodes)';
const MEMORY = `Memory after ${VIEW_CHANGES} view changes`;
/** The titles of the tests on the shared server; each topology graph is a test of its own. */
const PARTS = {
  interactions: 'interactions',
  traffic: 'bytes and requests per view',
  frames: 'frame rate',
  memory: 'memory after view changes',
};
const started = (info: TestInfo, part: string) => write(info, { part });

/** What each test must have measured. A test names itself with `started` before it does anything. */
function expectedMetrics(): Map<string, string[]> {
  const withResult = Object.entries(ACTIONS).filter(([k]) => k !== 'diffNext' && k !== 'lineageNode').map(([, name]) => name);
  const received = (n: string) => ['cold', 'warm'].flatMap((t) => [`${n}, ${t}: received`, `${n}, ${t}: requests`]);
  return new Map([
    [PARTS.interactions, [...Object.values(ACTIONS).map((n) => `${n}: delay`), ...withResult.map((n) => `${n}: until shown`)]],
    [PARTS.traffic, VIEWS.flatMap((v) => received(v.name))],
    [PARTS.frames, [SCROLL_RUNS, PAN_LINEAGE].map((n) => `${n}: frame rate`)],
    [PARTS.memory, ['JS heap', 'heap growth', 'DOM node growth', 'listener growth'].map((n) => `${MEMORY}: ${n}`)],
    ...GRAPHS.map(graphName).map((g): [string, string[]] => [g, [
      ...received(g), `${g}: pan: frame rate`,
      ...['Table', 'Treemap', 'Call-graph', 'expand a cluster'].map((a) => `${g}: ${a}: delay`),
    ]]),
  ]);
}

/** Bytes and requests of one view: a first visit in a new context, then a second one in it. */
async function measureTraffic(info: TestInfo, browser: Browser, server: LiveServer, name: string, visit: (page: Page) => Promise<void>): Promise<void> {
  const context = await browser.newContext({ viewport: VIEWPORT });
  try {
    for (const temperature of ['cold', 'warm']) {
      const page = await newPage(context, server);
      const seen = await traffic(page);
      await visit(page);
      const { requests, bytes } = await seen.quiet();
      record(info, `${name}, ${temperature}: received`, 'kB', bytes / 1000);
      record(info, `${name}, ${temperature}: requests`, 'requests', requests);
      await page.close();
    }
  } finally {
    await context.close();
  }
}

// ── The measurement ───────────────────────────────────────────────────────

test.describe('dashboard', () => {
  let server: LiveServer | undefined;

  test.beforeAll(async ({ browser }, info) => {
    test.setTimeout(15 * 60_000);
    requireBrowser();
    server = await startServer(0, {
      logFile: join(info.project.outputDir, `nova-serve-dashboard${suffix(info.repeatEachIndex)}.log`),
      prepare: seeded({ runs: RUNS, events: EVENTS, 'lineage-nodes': LINEAGE_NODES }),
    });
    const headers = { Authorization: `Bearer ${server.token}` };
    const total = (await (await fetch(`${server.base}/api/runs/search?limit=1`, { headers })).json()) as { total_approx: number };
    // The indexed runs and the 22 with a capsule: else the numbers are of another size.
    expect(total.total_approx).toBe(RUNS + 22);
    const version = (await (await fetch(`${server.base}/api/version`, { headers })).json()) as Record<string, unknown>;
    write(info, { fact: { browser: `Chromium ${browser.version()}`, server: version.version ?? version } });
  });
  test.afterAll(async () => { await server?.stop(); });

  test(PARTS.interactions, async ({ browser }, info) => {
    started(info, PARTS.interactions);
    await repeat(info, 'Runs and run detail', REPEATS, (n) => onNewPage(browser, server!, async (page) => {
      await open(page, server!, 'tab=runs', ROW);
      // An older run each time, so that no answer comes from a cache.
      const old = String(Math.floor(RUNS * 0.7) + n).padStart(7, '0');
      const search = page.getByRole('searchbox', { name: 'Search run_id or command' });
      await search.click();
      await action(info, page, ACTIONS.search, async () => {
        await page.keyboard.type(`case=${old}`, { delay: 40 });
        await page.keyboard.press('Enter');
      }, row(`run-${old}`));

      await open(page, server!, 'tab=runs', ROW);
      await action(info, page, ACTIONS.status, () => page.getByRole('group', { name: 'Run status' }).getByRole('button', { name: 'failure', exact: true }).click(),
        { css: '[data-index="0"] [data-run-row="run-0000000"]' });

      await open(page, server!, 'tab=runs', ROW);
      await action(info, page, ACTIONS.openSmall, () => page.locator(row(SMALL).css).click(), opened(SMALL));
      await action(info, page, ACTIONS.openLarge, () => page.locator(row(LARGE).css).click(), opened(LARGE));
      const views = page.getByRole('tablist', { name: 'Run detail view' });
      await action(info, page, ACTIONS.trace, () => views.getByRole('tab', { name: 'Trace', exact: true }).click(), { css: '[id^="trace-row-"]' });
      await action(info, page, ACTIONS.traceRow, () => page.locator('[id^="trace-row-"] button').nth(3).click(), { css: '[id^="trace-row-"][data-selected="true"]' });
      await action(info, page, ACTIONS.events, () => views.getByRole('tab', { name: 'Events', exact: true }).click(), { css: EVENT_OPTION });
      const event = `${EVENT_OPTION}[aria-posinset="9"]`;
      // Not the event chosen in the trace, which this list shows as selected: else nothing would be timed.
      await expect(page.locator(event)).toHaveAttribute('aria-selected', 'false');
      await action(info, page, ACTIONS.eventRow, () => page.locator(event).click(), { css: `${event}[aria-selected="true"]` });
    }));

    await repeat(info, 'Diff', REPEATS, () => onNewPage(browser, server!, async (page) => {
      await open(page, server!, `tab=diff&run_a=${LARGE}&run_b=${LARGE_B}`, DIFF);
      // The report leaves the page as soon as a comparison starts, so what is awaited is the new one.
      await action(info, page, ACTIONS.diff, () => page.getByRole('button', { name: 'Diff', exact: true }).and(page.locator('[type="submit"]')).click(), DIFF);
      await action(info, page, ACTIONS.diffNext, () => page.getByRole('button', { name: 'Next difference' }).click());
    }));

    await repeat(info, 'Lineage', REPEATS, () => onNewPage(browser, server!, async (page) => {
      const explorer = await openWholeLineage(page, server!);
      await action(info, page, ACTIONS.lineageMore, () => explorer.getByRole('button', { name: 'Show 60 more', exact: true }).click(),
        { css: '[data-testid="lineage-shown-summary"]', text: 'Showing 120 ' });
      await action(info, page, ACTIONS.lineageNode, async () => {
        const node = await pointOn(page, '.react-flow__node');
        await page.mouse.click(node.x, node.y);
      });
      await action(info, page, ACTIONS.lineageTable,
        () => explorer.getByRole('group', { name: 'Presentation', exact: true }).getByRole('button', { name: 'Table', exact: true }).click(),
        { css: 'section[aria-label="Lineage explorer"] table tbody tr' });
    }));
  });

  test(PARTS.traffic, async ({ browser }, info) => {
    started(info, PARTS.traffic);
    for (const view of VIEWS) {
      await repeat(info, `Traffic of ${view.name}`, NETWORK_REPEATS, () =>
        measureTraffic(info, browser, server!, view.name, (page) => open(page, server!, view.query, view.shown)));
    }
  });

  test(PARTS.frames, async ({ browser }, info) => {
    started(info, PARTS.frames);
    await repeat(info, SCROLL_RUNS, SCROLL_REPEATS, () => onNewPage(browser, server!, async (page) => {
      await open(page, server!, 'tab=runs', ROW);
      // Nothing moves here: what this machine's browser reaches when it has nothing to do.
      let idle = 0;
      await frames(info, page, 'Idle page (reference)', () => page.waitForTimeout(1_500), async () => String(idle++));
      const more = page.getByRole('button', { name: 'Load more' });
      const heading = page.getByRole('heading', { name: /^Runs\s*\(/ });
      for (let i = 0; i < 9; i++) { // 50 runs a page, up to the list's own limit of 500
        const before = (await heading.textContent()) ?? '';
        await more.click();
        await expect(heading).not.toHaveText(before, { timeout: STEP_TIMEOUT });
      }
      await expect(heading).toContainText('(500 ');
      const list = await page.locator('[data-index]').first().evaluateHandle((el) => el.parentElement!.parentElement!);
      await page.locator('[data-index="1"]').hover();
      await frames(info, page, SCROLL_RUNS, async () => {
        for (let i = 0; i < 170; i++) {
          await page.mouse.wheel(0, 150);
          await page.waitForTimeout(12);
        }
      }, () => list.evaluate((el) => String(el.scrollTop)));
    }));

    await repeat(info, PAN_LINEAGE, SCROLL_REPEATS, () => onNewPage(browser, server!, async (page) => {
      const explorer = await openWholeLineage(page, server!);
      for (const shown of [120, 180, 240]) {
        await explorer.getByRole('button', { name: 'Show 60 more', exact: true }).click();
        await firstFrameWith(page, { css: '[data-testid="lineage-shown-summary"]', text: `Showing ${shown} ` });
      }
      const graph = explorer.locator('.react-flow').first();
      await graph.scrollIntoViewIfNeeded();
      const viewport = graph.locator('.react-flow__viewport');
      await frames(info, page, PAN_LINEAGE, () => drag(page, '.react-flow__pane', true), () => viewport.evaluate((el) => (el as HTMLElement).style.transform));
    }));
  });

  test(PARTS.memory, async ({ browser }, info) => {
    started(info, PARTS.memory);
    const stops: Array<[string, Shown]> = [
      ['Runs', ROW],
      ['Lineage', { css: '[data-testid="lineage-shown-summary"]' }],
      ['Diff', { css: '[aria-label="Run A"]' }],
      ['Registry', { css: 'main' }],
      ['Home', { css: 'main', text: 'Recent Activity' }],
    ];
    await repeat(info, MEMORY, MEMORY_REPEATS, () => onNewPage(browser, server!, async (page) => {
      await open(page, server!, '', VIEWS[0].shown);
      const change = async (n: number) => {
        const [label, shown] = stops[n % stops.length];
        await revealTab(page, label);
        await tabButton(page, label).click();
        await expect(tabButton(page, label)).toHaveAttribute('aria-current', 'page');
        await firstFrameWith(page, shown);
        await page.waitForTimeout(400);
      };
      // One round first: every view's code is loaded before the first reading.
      for (let n = 0; n < stops.length; n++) await change(n);
      const cdp = await openMetrics(page);
      const before = await heapAfterGc(cdp);
      for (let n = 0; n < VIEW_CHANGES; n++) await change(n);
      const after = await heapAfterGc(cdp);
      record(info, `${MEMORY}: JS heap`, 'kB', after.heapUsed / 1000);
      record(info, `${MEMORY}: heap growth`, 'kB', (after.heapUsed - before.heapUsed) / 1000);
      record(info, `${MEMORY}: DOM node growth`, 'nodes', after.nodes - before.nodes);
      record(info, `${MEMORY}: listener growth`, 'listeners', after.listeners - before.listeners);
    }));
  });
});

/** The Lineage tab holding every edge of the store, 60 nodes drawn. */
async function openWholeLineage(page: Page, server: LiveServer): Promise<Locator> {
  await open(page, server, 'tab=lineage', { css: '[data-testid="lineage-shown-summary"]' });
  await page.locator('label', { hasText: /^\s*Show:/ }).getByRole('combobox').selectOption('5000');
  await firstFrameWith(page, { css: '[data-testid="lineage-shown-summary"]', text: `of ${LINEAGE_NODES} nodes` });
  return page.getByRole('region', { name: 'Lineage explorer', exact: true });
}

for (const nodes of GRAPHS) {
  const name = graphName(nodes);

  test(name, async ({ browser }, info) => {
    started(info, name);
    requireBrowser();
    const server = await startServer(0, {
      logFile: join(info.project.outputDir, `nova-serve-graph-${nodes}${suffix(info.repeatEachIndex)}.log`),
      serveArgs: ['--topology'],
      prepare: seeded({ 'graph-nodes': nodes }),
    });
    try {
      const took = await graphReady(server, nodes);
      if (took === null) {
        write(info, { notRun: { what: name, reason: `the server had not grouped the whole graph after ${GRAPH_READY_TIMEOUT / 60_000} minutes` } });
        return;
      }
      record(info, `${name}: server groups the graph`, 's', took / 1000);
      /** False when the browser cannot draw the graph: the viewer then shows its table. */
      const load = async (page: Page): Promise<boolean> => {
        const drawn = page.waitForResponse((r) => r.url().includes('/topology/cluster-edges'), { timeout: STEP_TIMEOUT });
        await page.goto(`${server.base}/topology/`);
        await (await drawn).finished();
        const drawable = (await page.getByRole('status').filter({ hasText: 'WebGL' }).count()) === 0;
        await firstFrameWith(page, { css: drawable ? `${GRAPH} canvas` : 'table tbody tr' });
        await page.waitForTimeout(1_000); // the fit animation
        return drawable;
      };
      let drawable = false;
      await onNewPage(browser, server, async (page) => { drawable = await load(page); });
      if (!drawable) {
        write(info, { notRun: { what: name, reason: 'not measured: no WebGL' } });
        return;
      }
      const mode = (page: Page, label: string) => page.getByRole('button', { name: label, exact: true });
      const pressed = (label: string): Shown => ({ css: 'button[aria-pressed="true"]', text: label });

      await repeat(info, name, REPEATS, () => onNewPage(browser, server, async (page) => {
        await load(page);
        await action(info, page, `${name}: Call-graph`, () => mode(page, 'Call-graph').click(), pressed('Call-graph'));
        await action(info, page, `${name}: Treemap`, () => mode(page, 'Treemap').click(), pressed('Treemap'));
        await action(info, page, `${name}: Table`, () => mode(page, 'Table').click(), { css: 'table tbody tr' });
        // A row of the table expands its cluster in the graph.
        await action(info, page, `${name}: expand a cluster`, () => page.locator('table tbody tr').first().click(), pressed('Cluster'));
      }));
      await repeat(info, `${name}: pan`, SCROLL_REPEATS, () => onNewPage(browser, server, async (page) => {
        await load(page);
        const graph = page.locator(GRAPH);
        // Sigma lays an element of its own over its canvases for the mouse, and a drag that starts
        // on a node pans too: any point of the graph will do.
        await frames(info, page, `${name}: pan`, () => drag(page, GRAPH, false), async () => (await graph.screenshot()).toString('base64'));
      }));
      await repeat(info, `Traffic of ${name}`, NETWORK_REPEATS, () => measureTraffic(info, browser, server, name, async (page) => { await load(page); }));
    } finally {
      await server.stop();
    }
  });
}

/** Load the capsules into the topology; milliseconds until every node is in a cluster, or null. */
async function graphReady(server: LiveServer, nodes: number): Promise<number | null> {
  const headers = { Authorization: `Bearer ${server.token}` };
  const started = Date.now();
  while (Date.now() - started < GRAPH_READY_TIMEOUT) {
    // Asked again until all are in: a seed that ends while a grouping runs does not start another.
    const answer = await fetch(`${server.base}/api/topology/seed`, {
      method: 'POST', headers, signal: AbortSignal.timeout(GRAPH_READY_TIMEOUT),
    }).catch(() => null);
    if (answer && !answer.ok) throw new Error(`topology seed: HTTP ${answer.status}`);
    const rows = (await (await fetch(`${server.base}/topology/cluster-list`, { headers })).json()) as Array<{ agent_count: number }>;
    if (rows.reduce((sum, r) => sum + r.agent_count, 0) === nodes) return Date.now() - started;
    await new Promise((r) => setTimeout(r, 2_000));
  }
  return null;
}

// ── The report ────────────────────────────────────────────────────────────

function machine(): Record<string, unknown> {
  return {
    ...machineFacts(),
    viewport: `${VIEWPORT.width}x${VIEWPORT.height}`,
    rendering: 'headless, software WebGL (SwiftShader), no GPU',
  };
}

test('report', async ({}, info) => {
  const lines = existsSync(rawFile(info))
    ? readFileSync(rawFile(info), 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l) as Line)
    : [];
  const samples = lines.flatMap((l) => ('sample' in l ? [l.sample] : []));
  const failures = lines.flatMap((l) => ('failure' in l ? [l.failure] : []));
  const stopped = lines.flatMap((l) => ('notRun' in l ? [l.notRun] : []));
  const ran = new Set(lines.flatMap((l) => ('part' in l ? [l.part] : [])));
  const expected = [...expectedMetrics()];
  const missing = missingMetrics(expected.flatMap(([part, metrics]) => (ran.has(part) ? metrics : [])), samples).filter((m) => !stopped.some((s) => m.what.startsWith(s.what)));
  const report = {
    format: 'dashboard-perf/1',
    measuredAt: new Date().toISOString(),
    machine: { ...machine(), ...Object.assign({}, ...lines.flatMap((l) => ('fact' in l ? [l.fact] : []))) },
    fixture: { runs: RUNS, callsInLongRun: EVENTS, lineageNodes: LINEAGE_NODES, graphNodes: GRAPHS, repeats: REPEATS },
    notes: [
      `delay: the Event Timing API reports nothing under ${EVENT_FLOOR_MS} ms and rounds to 8 ms; ${EVENT_FLOOR_MS} means "at most ${EVENT_FLOOR_MS}"`,
      'p95: 95% of the samples are this good or better; with fewer than 20 samples it is the worst one',
      'no value is compared with a budget',
    ],
    metrics: summarize(samples),
    notRun: [
      ...stopped,
      ...missing,
      ...expected.filter(([part]) => !ran.has(part)).map(([part]) => ({ what: part, reason: 'this run did not start it (left out with -g, or the run failed before it)' })),
      ...(RUNS < 1_000_000 ? [{ what: '1,000,000 runs', reason: 'opt in with NOVA_PERF_RUNS=1000000' }] : []),
      ...(Math.max(...GRAPHS) < 100_000 ? [{ what: 'a topology graph of 100,000 nodes', reason: 'opt in with NOVA_PERF_GRAPH_NODES=100000' }] : []),
      { what: 'other widths, other browsers, a GPU, a real network', reason: 'not part of this measurement' },
    ],
    failures,
  };
  const file = reportFile(info);
  writeFileSync(file, `${JSON.stringify(report, null, 2)}\n`);
  console.log(`dashboard-perf ${JSON.stringify(report)}`);
  console.log(`\nMachine: ${JSON.stringify(report.machine)}\n\n${toTable(report.metrics, report.notRun)}\n\nReport: ${file}`);
  // A test is not told how many repeats `--repeat-each` asked for (info.project.repeatEach stays 1),
  // so every repeat after the first compares itself with all before it; the last one has them all.
  if (info.repeatEachIndex > 0) {
    const runs = Array.from({ length: info.repeatEachIndex + 1 }, (_, i) => (JSON.parse(readFileSync(reportFile(info, i), 'utf8')) as { metrics: Summary[] }).metrics);
    const apart = spread(runs);
    writeFileSync(join(info.project.outputDir, 'dashboard-perf-spread.json'), `${JSON.stringify({ format: 'dashboard-perf-spread/1', machine: report.machine, fixture: report.fixture, metrics: apart }, null, 2)}\n`);
    console.log(`\nHow far ${runs.length} runs are apart:\n\n${spreadTable(apart)}`);
  }
  expect(samples.length, 'samples recorded').toBeGreaterThan(0);
  expect(failures, 'every scenario could be measured').toEqual([]);
  expect(missing, 'every metric has samples').toEqual([]);
  expect(stopped, 'no scenario was left out').toEqual([]);
});
