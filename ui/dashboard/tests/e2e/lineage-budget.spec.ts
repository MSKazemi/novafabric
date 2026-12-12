/**
 * Real-browser budgets for the Lineage tab at 10,000 nodes (issue #274).
 *
 * The jsdom test (tests/unit/heavy-views-dom-bounded.test.tsx) bounds the
 * table view's rows; this suite drives the production build in Chromium
 * against a mocked store whose 5,000 edges span 10,000 distinct nodes (the
 * most the tab can load: see `lineageEdges` in fixtures/scale.ts) and checks
 * what a real browser holds:
 *
 * - the "Showing N of M nodes" line states the true total, 10,000, while the
 *   graph draws at most the explorer's budget of nodes, and at most its hard
 *   ceiling after every "Show more";
 * - the Table and Outline views, the text alternatives to the graph, are
 *   reachable and hold the same bounded node set;
 * - switching Lineage -> Registry -> Lineage repeatedly, reloading the 10,000
 *   nodes on every visit, does not keep growing the JS heap, the DOM node
 *   count or the event-listener count.
 *
 * Every number is a count or a byte size, read from the live DOM or through
 * the DevTools Protocol after a forced garbage collection. Nothing here times
 * anything: frame rate and interaction latency are not measured.
 * Budgets: `ui/dashboard/browser-budget.json` (`lineage`, `lineageNavigation`).
 */
import { test, expect, type Page } from '@playwright/test';
import { gotoDashboard, mockApi, revealTab, tabButton } from './fixtures/dashboard';
import {
  BROWSER_BUDGET,
  expectNoVersionNotice,
  heapAfterGc,
  lineageEdges,
  localeNumber,
  mountedElements,
  openMetrics,
  reportAndCheck,
  routeLineageEdges,
  settle,
} from './fixtures/scale';

const { fixture, budget } = BROWSER_BUDGET;
/** `ENTITY_NODE_BUDGET` in src/lib/lineageScope.ts: nodes drawn before "Show more". */
const ENTITY_NODE_BUDGET = 60;
/** `ENTITY_NODE_STEP`: each "Show more" adds this many. */
const ENTITY_NODE_STEP = 60;
/** `ENTITY_NODE_CEILING`: the hard bound; past it only a narrower scope helps. */
const ENTITY_NODE_CEILING = 240;
/** LineageTab's first "Show" value: the tab opens with this many edges. */
const DEFAULT_EDGE_LIMIT = 100;

/** Built once per worker: the same 5,000 edges answer every request. */
const EDGES = lineageEdges(fixture.lineageNodeTotal);

test.skip(({ browserName }) => browserName !== 'chromium', 'reads Chromium DevTools Protocol metrics');

const explorer = (page: Page) => page.getByRole('region', { name: 'Lineage explorer', exact: true });
const summary = (page: Page) => page.getByTestId('lineage-shown-summary');
/** LineageTab's "Show: N edges" select (its name changes with the value, so it is found by its label text). */
const edgeLimit = (page: Page) => page.locator('label', { hasText: /^\s*Show:/ }).getByRole('combobox');
const graphNodes = (page: Page) => explorer(page).locator('.react-flow__node');
const viewButton = (page: Page, name: 'Graph' | 'Table' | 'Outline') =>
  explorer(page).getByRole('group', { name: 'Presentation', exact: true }).getByRole('button', { name, exact: true });

/** The summary line for `shown` of every node in the loaded edges. */
function shownOfTotal(shown: number): RegExp {
  const total = fixture.lineageNodeTotal;
  return new RegExp(
    `^Showing ${localeNumber(shown)} of ${localeNumber(total)} nodes in the loaded edges; ${localeNumber(total - shown)} not shown\\.$`,
  );
}

/** Raise "Show" to the largest option and wait until the explorer holds every node. */
async function loadWholeStore(page: Page): Promise<void> {
  await edgeLimit(page).selectOption(String(fixture.lineageEdgeLimit));
  await expect(summary(page)).toHaveText(shownOfTotal(ENTITY_NODE_BUDGET));
}

async function openLineageAtScale(page: Page): Promise<void> {
  await mockApi(page);
  await routeLineageEdges(page, EDGES);
  await gotoDashboard(page, 'tab=lineage');
  await expect(explorer(page)).toBeVisible();
  // The tab opens on its default page of edges, and says the store holds more.
  await expect(summary(page)).toContainText(`of ${2 * DEFAULT_EDGE_LIMIT} nodes`);
  await expect(explorer(page).getByText(/The store holds older edges that were not loaded/)).toBeVisible();
  await loadWholeStore(page);
}

test(`Lineage tab at ${fixture.lineageNodeTotal.toLocaleString('en-US')} nodes draws a bounded set and states the true total`, async ({ page }, testInfo) => {
  test.setTimeout(180_000);
  await openLineageAtScale(page);
  const total = fixture.lineageNodeTotal;
  const edgeTotal = EDGES.length;

  // Every edge the store holds is loaded, and the explorer says so.
  await expect(explorer(page).getByText(/The store holds older edges that were not loaded/)).toHaveCount(0);
  await expect(explorer(page).getByText(
    new RegExp(`newest ${localeNumber(edgeTotal)} edges of ${localeNumber(edgeTotal)} in the store`),
  )).toBeVisible();

  // Graph view: the default budget of nodes is drawn; the rest is a count, not dropped silently.
  await expect(viewButton(page, 'Graph')).toHaveAttribute('aria-pressed', 'true');
  await expect(graphNodes(page)).toHaveCount(ENTITY_NODE_BUDGET);
  await expect(explorer(page).getByRole('status').filter({ hasText: `${total - ENTITY_NODE_BUDGET} more nodes not drawn` })).toBeVisible();

  // "Show more" up to the hard ceiling; then the control is gone and only a narrower scope helps.
  for (let shown = ENTITY_NODE_BUDGET; shown < ENTITY_NODE_CEILING; shown += ENTITY_NODE_STEP) {
    await explorer(page).getByRole('button', { name: `Show ${ENTITY_NODE_STEP} more`, exact: true }).click();
    await expect(summary(page)).toHaveText(shownOfTotal(shown + ENTITY_NODE_STEP));
  }
  await expect(explorer(page).getByRole('button', { name: /^Show \d+ more$/ })).toHaveCount(0);
  await expect(explorer(page).getByRole('status').filter({ hasText: `${total - ENTITY_NODE_CEILING} more nodes not drawn` })).toBeVisible();
  await expect(graphNodes(page)).toHaveCount(ENTITY_NODE_CEILING);
  await settle(page);
  const drawnGraphNodes = await graphNodes(page).count();
  let maxElements = await mountedElements(page);

  // Table view, the text alternative: the same bounded node set, the same true total.
  await viewButton(page, 'Table').click();
  await expect(viewButton(page, 'Table')).toHaveAttribute('aria-pressed', 'true');
  await expect(graphNodes(page)).toHaveCount(0);
  await expect(summary(page)).toHaveText(shownOfTotal(ENTITY_NODE_CEILING));
  const nodeRows = explorer(page).getByRole('table', { name: /^Nodes \(/ }).locator('tbody tr');
  await expect(nodeRows).toHaveCount(ENTITY_NODE_CEILING);
  // Whole pairs are kept (see lineageEdges), so every drawn node's edge is listed too.
  await expect(explorer(page).getByRole('table', { name: /^Edges \(/ }).locator('tbody tr')).toHaveCount(ENTITY_NODE_CEILING / 2);
  await settle(page);
  const tableRows = await nodeRows.count();
  maxElements = Math.max(maxElements, await mountedElements(page));

  // Outline view, the keyboard alternative: one top-level item per drawn node, branches closed.
  await viewButton(page, 'Outline').click();
  await expect(viewButton(page, 'Outline')).toHaveAttribute('aria-pressed', 'true');
  const items = explorer(page).getByRole('tree', { name: 'Lineage outline', exact: true }).getByRole('treeitem');
  await expect(items).toHaveCount(ENTITY_NODE_CEILING);
  await settle(page);
  const outlineItems = await items.count();
  maxElements = Math.max(maxElements, await mountedElements(page));

  await expectNoVersionNotice(page);
  const cdp = await openMetrics(page);
  const heap = await heapAfterGc(cdp);
  await cdp.detach();

  const b = budget.lineage;
  await reportAndCheck(testInfo, [
    { metric: 'lineage.maxDrawnGraphNodes', value: drawnGraphNodes, budget: b.maxDrawnGraphNodes, unit: 'nodes' },
    { metric: 'lineage.maxNodeTableRows', value: tableRows, budget: b.maxNodeTableRows, unit: 'rows' },
    { metric: 'lineage.maxOutlineItems', value: outlineItems, budget: b.maxOutlineItems, unit: 'items' },
    { metric: 'lineage.maxMountedElements', value: maxElements, budget: b.maxMountedElements, unit: 'elements' },
    { metric: 'lineage.jsHeapUsedBytes', value: heap.heapUsed, budget: b.jsHeapUsedBytes, unit: 'bytes' },
  ]);
});

test('a store whose best-ranked nodes do not touch each other still draws edges', async ({ page }) => {
  test.setTimeout(120_000);
  // Every edge is run -> asset and every degree is 1, so "degree, then id" ranks all the assets
  // (ids starting "asset:") before any run: the first 60 nodes by rank share no edge. Before the
  // fix, the graph drew none of the loaded edges and said "No lineage edges yet".
  const pairs = lineageEdges(2 * DEFAULT_EDGE_LIMIT).map((edge, i) => ({
    ...edge,
    edge_type: 'consumed',
    source: `run:r${String(i).padStart(4, '0')}`,
    target: `asset:a${String(i).padStart(4, '0')}@1`,
  }));
  await mockApi(page);
  await routeLineageEdges(page, pairs);
  await gotoDashboard(page, 'tab=lineage');
  await expect(explorer(page)).toBeVisible();
  await expect(summary(page)).toContainText(`of ${2 * DEFAULT_EDGE_LIMIT} nodes`);
  await expect(explorer(page).getByText(/No lineage edges yet/)).toHaveCount(0);
  await settle(page);
  const nodes = await graphNodes(page).count();
  expect(nodes, 'the graph draws a bounded, non-empty set of nodes').toBeGreaterThan(0);
  expect(nodes).toBeLessThanOrEqual(ENTITY_NODE_BUDGET);
  await expect(explorer(page).locator('.react-flow__edge').first()).toBeAttached();
});

test(`switching Lineage -> Registry -> Lineage at ${fixture.lineageNodeTotal.toLocaleString('en-US')} nodes does not keep growing the heap, DOM nodes or listeners`, async ({ page }, testInfo) => {
  test.setTimeout(300_000);
  await openLineageAtScale(page);

  const cycle = async () => {
    await revealTab(page, 'Registry');
    await tabButton(page, 'Registry').click();
    await expect(tabButton(page, 'Registry')).toHaveAttribute('aria-current', 'page');
    await expect(explorer(page)).toHaveCount(0);
    await revealTab(page, 'Lineage');
    await tabButton(page, 'Lineage').click();
    await expect(tabButton(page, 'Lineage')).toHaveAttribute('aria-current', 'page');
    await expect(explorer(page)).toBeVisible();
    // A remounted tab starts from its default "Show" again; load the whole store every visit.
    await loadWholeStore(page);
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

  const nav = budget.lineageNavigation;
  await reportAndCheck(testInfo, [
    { metric: 'lineageNavigation.jsHeapUsedBytes', value: after.heapUsed, budget: nav.jsHeapUsedBytes, unit: 'bytes' },
    { metric: 'lineageNavigation.jsHeapGrowthBytes', value: after.heapUsed - before.heapUsed, budget: nav.jsHeapGrowthBytes, unit: 'bytes' },
    { metric: 'lineageNavigation.domNodeGrowth', value: after.nodes - before.nodes, budget: nav.domNodeGrowth, unit: 'nodes' },
    { metric: 'lineageNavigation.jsEventListenerGrowth', value: after.listeners - before.listeners, budget: nav.jsEventListenerGrowth, unit: 'listeners' },
  ]);
});
