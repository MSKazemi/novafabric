/**
 * Large synthetic fixtures and measurement helpers for the real-browser budget
 * gate (issue #261, second slice).
 *
 * Everything here is generated, deterministic and public-safe: run ids are
 * `run-000000`…, commands are `python agent.py --case=N`, lineage nodes are
 * `run:run-000000`, `asset:dataset-000001@1`, … (issue #274), and no value comes
 * from a real capsule. The server is mocked with Playwright route
 * interception (see `fixtures/dashboard.ts`), so no `nova serve` runs.
 *
 * The measurements in this file are counts and bytes, never wall-clock times (those are in
 * `interaction.ts`, and have no budget):
 * - mounted DOM elements, read from the live document;
 * - JS heap, DOM node and event-listener counts, read through the Chrome
 *   DevTools Protocol (`Performance.getMetrics`) right after a forced garbage
 *   collection (`HeapProfiler.collectGarbage`), so what is counted is what the
 *   page still holds, not garbage that has not been collected yet.
 */
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import type { CDPSession, Page, TestInfo } from '@playwright/test';
import { expect } from '@playwright/test';

/** `ui/dashboard/browser-budget.json`, read once per worker. */
export const BUDGET_FILE = 'ui/dashboard/browser-budget.json';

interface NavigationBudget {
  jsHeapUsedBytes: number;
  jsHeapGrowthBytes: number;
  domNodeGrowth: number;
  jsEventListenerGrowth: number;
}

interface BudgetFile {
  fixture: {
    serverRunTotal: number;
    runPageSize: number;
    eventsInOneCapsule: number;
    navigationCycles: number;
    interactionRepeats: number;
    lineageNodeTotal: number;
    lineageEdgeLimit: number;
  };
  budget: {
    runsList: { maxMountedRunRows: number; maxMountedElements: number; jsHeapUsedBytes: number };
    eventsView: { maxRenderedEventRows: number; maxMountedElements: number; jsHeapUsedBytes: number };
    navigation: NavigationBudget;
    lineage: {
      maxDrawnGraphNodes: number;
      maxNodeTableRows: number;
      maxOutlineItems: number;
      maxMountedElements: number;
      jsHeapUsedBytes: number;
    };
    lineageNavigation: NavigationBudget;
    network: {
      bootApiCalls: number;
      bootAppRequests: number;
      maxApiCallsPerTab: number;
      allTabsApiCalls: number;
      loadMoreApiCalls: number;
    };
  };
}

export const BROWSER_BUDGET: BudgetFile = JSON.parse(
  readFileSync(fileURLToPath(new URL('../../../browser-budget.json', import.meta.url)), 'utf8'),
) as BudgetFile;

// ── Synthetic data ────────────────────────────────────────────────────────

const T0 = Date.UTC(2026, 10, 27, 10, 0, 0);

/** Every seventh run of the synthetic population failed, the newest one included. */
export const FAILED_EVERY = 7;

/** One run of the synthetic population; index 0 is the newest. */
export function scaleRun(i: number) {
  const failed = i % FAILED_EVERY === 0;
  return {
    run_id: `run-${String(i).padStart(6, '0')}`,
    status: failed ? 'failure' : 'success',
    created_at: new Date(T0 - i * 60_000).toISOString(),
    finished_at: new Date(T0 - i * 60_000 + 4_000).toISOString(),
    duration_ms: 4_000,
    exit_code: failed ? 1 : 0,
    model_call_count: 3,
    tool_call_count: 2,
    mutating_tool_count: 0,
    command: ['python', 'agent.py', `--case=${i}`],
    novafabric_version: '0.110.0',
    capsule_path: `/capsules/run-${String(i).padStart(6, '0')}`,
  };
}

/**
 * Answer `GET /api/runs/search` as a server holding `total` runs would:
 * keyset pages of `pageSize`, the cursor being the next offset, and the
 * approximate total on every page. A status-filtered query (the Run
 * Explorer's "Failed runs first" strip) gets an empty page: it is not what
 * the counts of this gate measure. With `failures`, `status=failure` is answered
 * with the failed runs of the population, for a test that changes the filter.
 */
export async function routeRunSearch(page: Page, total: number, pageSize: number, { failures = false } = {}): Promise<void> {
  await page.route(
    (url) => url.pathname === '/api/runs/search',
    (route) => {
      const url = new URL(route.request().url());
      const status = url.searchParams.get('status');
      const onlyFailed = failures && status === 'failure';
      if (status && !onlyFailed) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ items: [], next_cursor: null, total_approx: 0 }),
        });
      }
      const offset = Number(url.searchParams.get('cursor') ?? '0') || 0;
      const step = onlyFailed ? FAILED_EVERY : 1;
      const matching = Math.ceil(total / step);
      const end = Math.min(offset + pageSize, matching);
      const items = [];
      for (let i = offset; i < end; i++) items.push(scaleRun(i * step));
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ items, next_cursor: end < matching ? String(end) : null, total_approx: matching }),
      });
    },
  );
}

/**
 * A capsule (`GET /api/runs/{id}`) with `n` recorded events: 60% model calls,
 * the rest tool calls, one second apart, every 97th one failed.
 */
export function largeCapsule(runId: string, n: number) {
  const models = Math.round(n * 0.6);
  const at = (k: number) => new Date(T0 + k * 1_000).toISOString();
  const status = (k: number) => (k % 97 === 96 ? 'error' : 'success');
  const model_calls = Array.from({ length: models }, (_, k) => ({
    model_call_id: `mc-${k}`,
    'gen_ai.system': 'synthetic',
    'gen_ai.request.model': `model-${k % 5}`,
    started_at: at(2 * k),
    duration_ms: 800,
    status: status(k),
  }));
  const tool_calls = Array.from({ length: n - models }, (_, k) => ({
    tool_call_id: `tc-${k}`,
    tool_name: `tool_${k % 9}`,
    agent_call_id: `mc-${k}`,
    started_at: at(2 * k + 1),
    duration_ms: 50,
    status: status(k + 1),
  }));
  return {
    run_id: runId,
    capsule_path: `/capsules/${runId}`,
    manifest: { run_id: runId, tool_call_count: tool_calls.length },
    trace: [],
    model_calls,
    tool_calls,
    lineage: [],
    assets: [],
    inputs: [],
    outputs: [],
  };
}

/** One `/api/lineage/edges` edge, every field the real handler sends. */
export interface ScaleLineageEdge {
  edge_id: string;
  edge_type: string;
  source: string;
  target: string;
  capsule_run_id: string;
  confidence: string;
  created_at: string;
  direction: string;
  schema_version: string;
  emitter: { name: string; version: string };
}

/**
 * The newest-first edges of a lineage store whose edges span `nodeTotal`
 * distinct nodes (issue #274).
 *
 * The Lineage tab loads at most 5,000 edges (its largest "Show" option,
 * `LIMIT_OPTIONS` in LineageTab.tsx), and 5,000 edges reach 10,000 distinct
 * nodes only when no two edges share an endpoint. So this store is
 * `nodeTotal / 2` disjoint pairs: the most nodes the tab can hold at once. It
 * tests the explorer's node bound, not the layout of a connected graph.
 *
 * Pair `k` cycles through three shapes, so the overview has three node kinds:
 * a run that spawned a sub-run (`run:run-00000k` -> spawned -> `run:run-00000k-sub`),
 * a dataset version derived from the previous one, and a report derived from
 * its first draft. The two ends of a pair sort next to each other by node id,
 * so the explorer's bound (degree, then id: every degree here is 1) keeps whole
 * pairs and draws their edges. Deterministic: no randomness, no clock.
 */
export function lineageEdges(nodeTotal: number): ScaleLineageEdge[] {
  if (!Number.isInteger(nodeTotal) || nodeTotal < 2 || nodeTotal % 2 !== 0) {
    throw new Error(`lineageEdges needs an even node total of at least 2, got ${nodeTotal}`);
  }
  const edges: ScaleLineageEdge[] = [];
  for (let k = 0; k < nodeTotal / 2; k++) {
    const id = String(k).padStart(6, '0');
    const [edge_type, source, target]: [string, string, string] =
      k % 3 === 0 ? ['spawned', `run:run-${id}`, `run:run-${id}-sub`]
        : k % 3 === 1 ? ['derived_from', `asset:dataset-${id}@2`, `asset:dataset-${id}@1`]
          : ['derived_from', `artifact:report-${id}-v2`, `artifact:report-${id}-v1`];
    edges.push({
      edge_id: `edge-${id}`,
      edge_type,
      source,
      target,
      capsule_run_id: `run-${id}`,
      confidence: 'declared',
      created_at: new Date(T0 - k * 1_000).toISOString(),
      direction: 'forward',
      schema_version: '1',
      emitter: { name: 'nova', version: '0.110.0' },
    });
  }
  return edges;
}

/**
 * Answer `GET /api/lineage/edges?limit=N` as a store holding `edges` would
 * (bounded paging, ADR-0199): the newest `limit` edges, the true `total`, and
 * `truncated: true` whenever older edges were left out. Registered after
 * `mockApi()`, so it takes precedence over that table for this one path.
 */
export async function routeLineageEdges(page: Page, edges: ScaleLineageEdge[]): Promise<void> {
  await page.route(
    (url) => url.pathname === '/api/lineage/edges',
    (route) => {
      const url = new URL(route.request().url());
      const limit = Math.max(1, Number(url.searchParams.get('limit') ?? '2000') || 2000);
      const items = edges.slice(0, limit);
      const truncated = items.length < edges.length;
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          count: items.length,
          edges: items,
          total: edges.length,
          next_cursor: truncated ? String(items.length) : null,
          truncated,
        }),
      });
    },
  );
}

/** Matches `n` as `toLocaleString()` prints it, whatever the group separator. */
export function localeNumber(n: number): string {
  return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, '[.,\\s\\u202f]?');
}

// ── Measurement ───────────────────────────────────────────────────────────

/** Let React commit and the virtualizer re-measure: two animation frames. */
export async function settle(page: Page): Promise<void> {
  await page.evaluate(
    () => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))),
  );
}

/**
 * The version-mismatch notice (`data-testid="version-notice"`, issue #263) must
 * not be on screen while measuring: it would add elements and heap the budgets
 * do not account for. Every gate test goes through `mockApi()`, so
 * `GET /api/version` is answered by the shared `defaultRoutes()` table in
 * fixtures/dashboard.ts — the one place to keep a matching-server answer. On a
 * build without the version probe this passes trivially; once the probe exists
 * it fails loudly if the mock ever lets the notice show.
 */
export async function expectNoVersionNotice(page: Page): Promise<void> {
  await expect(page.getByTestId('version-notice')).toHaveCount(0);
}

/** Elements attached to the document right now (detached trees are not counted). */
export function mountedElements(page: Page): Promise<number> {
  return page.evaluate(() => document.getElementsByTagName('*').length);
}

/** Chromium-only: a DevTools Protocol session with the domains the gate reads. */
export async function openMetrics(page: Page): Promise<CDPSession> {
  const cdp = await page.context().newCDPSession(page);
  await cdp.send('Performance.enable');
  await cdp.send('HeapProfiler.enable');
  return cdp;
}

export interface HeapSnapshot {
  /** `JSHeapUsedSize`, bytes. */
  heapUsed: number;
  /** `Nodes`: DOM nodes alive in the renderer, attached or not. */
  nodes: number;
  /** `JSEventListeners`. */
  listeners: number;
}

/** Collect garbage twice (the first pass can leave finalizers queued), then read the counters. */
export async function heapAfterGc(cdp: CDPSession): Promise<HeapSnapshot> {
  await cdp.send('HeapProfiler.collectGarbage');
  await cdp.send('HeapProfiler.collectGarbage');
  const { metrics } = await cdp.send('Performance.getMetrics');
  const get = (name: string) => {
    const m = metrics.find((x) => x.name === name);
    if (!m) throw new Error(`Performance.getMetrics returned no ${name}`);
    return m.value;
  };
  return { heapUsed: get('JSHeapUsedSize'), nodes: get('Nodes'), listeners: get('JSEventListeners') };
}

export interface Measurement {
  metric: string;
  value: number;
  budget: number;
  unit: string;
}

/**
 * Record every measurement (attached to the test, and written to
 * `budget-measurements.json` in its output directory for the CI artifact),
 * then check each against its budget. Soft assertions: one run reports every
 * metric over budget, not only the first.
 */
export async function reportAndCheck(testInfo: TestInfo, measurements: Measurement[]): Promise<void> {
  const body = JSON.stringify(
    { test: testInfo.titlePath.join(' › '), budgetFile: BUDGET_FILE, measurements },
    null,
    2,
  );
  await testInfo.attach('budget-measurements', { body, contentType: 'application/json' });
  writeFileSync(testInfo.outputPath('budget-measurements.json'), body);
  // Also in the job log, so a run's numbers can be read without downloading the artifact.
  console.log(`budget-measurements ${body}`);
  for (const m of measurements) {
    expect
      .soft(m.value, `${m.metric} = ${m.value} ${m.unit}, over its budget of ${m.budget} ${m.unit} (${BUDGET_FILE})`)
      .toBeLessThanOrEqual(m.budget);
  }
}
