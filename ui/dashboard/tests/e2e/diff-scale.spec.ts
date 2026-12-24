/**
 * Issue #270 — the Diff tab on two long runs, in a real browser against a mocked server.
 *
 * The gate (always on) compares 10,000 model calls and 10,000 tool calls, one pair
 * in 100 changed, and bounds what the page mounts: counts, not times, as in
 * browser-budget.spec.ts. Timings (render after the responses arrive, long tasks,
 * one "Next difference" step, one keystroke in the run picker on a 100,000-run
 * store) are printed and attached, never asserted.
 *
 * Those answers hold every pair, as an older server sends them: the page asks for
 * a part, and must also carry the whole. One scenario below answers in pages.
 *
 * `NOVA_DIFF_SCALE_CALLS=100000` measures another size and
 * `NOVA_DIFF_SCALE_CHANGED_EVERY=1` another share of changed pairs (every pair:
 * the case that bounds by the row window, not by the folded unchanged runs).
 */
import { test, expect, type Page } from '@playwright/test';
import { gotoDashboard, mockApi } from './fixtures/dashboard';
import { heapAfterGc, mountedElements, openMetrics, settle } from './fixtures/scale';

const CALLS = Number(process.env.NOVA_DIFF_SCALE_CALLS ?? 10_000);
const CHANGED_EVERY = Number(process.env.NOVA_DIFF_SCALE_CHANGED_EVERY ?? 100);
const STORE_RUNS = 100_000;
/** The Diff tab asks for one page of runs; the server's default page is 100. */
const RUN_PAGE = 100;
const RENDER_TIMEOUT = 240_000;
const BASE_ELEMENTS = 2_000;
/** Mounted elements for the whole page: each table draws a window of rows, however many pairs differ. */
const MAX_ELEMENTS = 15_000;

const changed = (i: number, every = CHANGED_EVERY) => i % every === every >> 1;
const ZERO = { a: { model_calls: 0, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } };

function diffBody(every: number) {
  const model = Array.from({ length: CALLS }, (_, i) => ({
    changed: changed(i, every), request_changed: false, response_changed: changed(i, every),
    model_call_id_a: `MC-${i}`, model_call_id_b: `MC-${i}`,
  }));
  const tool = Array.from({ length: CALLS }, (_, i) => ({
    changed: changed(i, every), result_changed: changed(i, every), tool_name: `tool_${i % 9}`,
    tool_call_id_a: `TC-${i}`, tool_call_id_b: `TC-${i}`,
  }));
  const differing = model.filter((p) => p.changed).length;
  return {
    run_a_id: 'run-000000',
    run_b_id: 'run-000001',
    report: {
      run_a_id: 'run-000000', run_b_id: 'run-000001', env_changes: [], output_changes: [],
      model_call_pairs: model, tool_call_pairs: tool, first_divergence: null,
    },
    summary: { changed: 2 * differing, added: 0, removed: 0 },
    sections: {},
    has_changes: differing > 0,
    skipped_malformed_lines: ZERO,
  };
}

function capsule(runId: string) {
  return {
    run_id: runId,
    trace: [],
    model_calls: Array.from({ length: CALLS }, (_, i) => ({
      model_call_id: `MC-${i}`, 'gen_ai.request.model': 'model-x',
      'gen_ai.request.messages': [{ role: 'user', content: `step ${i}` }],
    })),
    tool_calls: Array.from({ length: CALLS }, (_, i) => ({
      tool_call_id: `TC-${i}`, tool_name: `tool_${i % 9}`, arguments: { n: i },
    })),
  };
}

const runs = {
  total: STORE_RUNS,
  runs: Array.from({ length: RUN_PAGE }, (_, i) => ({
    run_id: `run-${String(i).padStart(6, '0')}`, command: ['python', 'agent.py', `--case=${i}`],
    created_at: new Date(Date.UTC(2026, 10, 27) - i * 60_000).toISOString(), exit_code: 0,
  })),
};

async function routeDiffTab(page: Page, every = CHANGED_EVERY): Promise<void> {
  await mockApi(page);
  // Bodies are built once: a 100,000-call response is about 25 MB.
  const bodies = new Map<string, string>([
    ['/api/runs', JSON.stringify(runs)],
    ['/api/diff', JSON.stringify(diffBody(every))],
    ['/api/runs/run-000000', JSON.stringify(capsule('run-000000'))],
    ['/api/runs/run-000001', JSON.stringify(capsule('run-000001'))],
  ]);
  await page.route((url) => bodies.has(url.pathname), (route) => route.fulfill({
    contentType: 'application/json', body: bodies.get(new URL(route.request().url()).pathname)!,
  }));
}

/** Milliseconds from an action in the page to the second animation frame after it. */
function interaction(page: Page, selector: string, action: 'click' | 'type'): Promise<number> {
  return page.evaluate(async ([css, kind]) => {
    const el = document.querySelector(css) as HTMLInputElement;
    const started = performance.now();
    if (kind === 'click') el.click();
    else {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, 'run-00005');
      el.dispatchEvent(new Event('input', { bubbles: true }));
    }
    await new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done())));
    return Math.round(performance.now() - started);
  }, [selector, action] as const);
}

test.skip(({ browserName }) => browserName !== 'chromium', 'reads Chromium DevTools Protocol metrics');

test(`the Diff tab on ${CALLS.toLocaleString('en-US')} model and tool calls per run mounts a bounded page`, async ({ page }, testInfo) => {
  test.setTimeout(RENDER_TIMEOUT + 60_000);
  await page.addInitScript(() => {
    const w = window as unknown as { longTasks: number[]; shownAt?: number };
    w.longTasks = [];
    new PerformanceObserver((list) => {
      for (const e of list.getEntries()) w.longTasks.push(e.duration);
    }).observe({ type: 'longtask', buffered: true });
    new MutationObserver(() => {
      if (w.shownAt === undefined && document.querySelector('[data-testid="aligned-diff"]')) w.shownAt = performance.now();
    }).observe(document, { childList: true, subtree: true });
  });
  await routeDiffTab(page);
  await gotoDashboard(page, 'run_a=run-000000&run_b=run-000001');
  await expect(page.getByRole('heading', { name: 'Structural diff' })).toBeVisible({ timeout: RENDER_TIMEOUT });
  await settle(page);

  const timing = await page.evaluate(() => {
    const w = window as unknown as { longTasks: number[]; shownAt: number };
    const responses = performance.getEntriesByType('resource')
      .filter((e) => /\/api\/(diff|runs\/run-)/.test(e.name))
      .map((e) => (e as PerformanceResourceTiming).responseEnd);
    return {
      renderAfterResponsesMs: Math.round(w.shownAt - Math.max(...responses)),
      longestTaskMs: Math.round(Math.max(0, ...w.longTasks)),
      longTaskTotalMs: Math.round(w.longTasks.reduce((s, d) => s + d, 0)),
    };
  });
  const elements = await mountedElements(page);
  const cdp = await openMetrics(page);
  const heap = await heapAfterGc(cdp);
  await cdp.detach();
  const nextDifferenceMs = await interaction(page, '[aria-label="Step through differences"] button:last-of-type', 'click');
  // A step that moves the window (the first table's next rows), when there is more than one.
  const later = '[data-boundary="later"] button';
  const moveWindowMs = (await page.locator(later).count()) > 0 ? await interaction(page, later, 'click') : null;
  // Last: typing another id takes the comparison off the page.
  const keystrokeClearingReportMs = await interaction(page, '[aria-label="Run A"]', 'type');

  const differing = Array.from({ length: CALLS }, (_, i) => changed(i)).filter(Boolean).length * 2;
  const body = JSON.stringify({
    callsPerStream: CALLS, changedPairs: differing, storeRuns: STORE_RUNS, elements,
    jsHeapUsedBytes: heap.heapUsed, ...timing, nextDifferenceMs, moveWindowMs, keystrokeClearingReportMs,
  });
  await testInfo.attach('diff-scale', { body, contentType: 'application/json' });
  console.log(`diff-scale ${body}`);

  expect(elements, 'mounted elements').toBeLessThanOrEqual(MAX_ELEMENTS);
});

test(`with every one of ${CALLS.toLocaleString('en-US')} pairs changed, the keyboard reaches the last one in a bounded page`, async ({ page }) => {
  test.setTimeout(RENDER_TIMEOUT + 60_000);
  await routeDiffTab(page, 1);
  await gotoDashboard(page, 'run_a=run-000000&run_b=run-000001');
  const view = page.getByTestId('aligned-diff');
  const models = view.getByRole('table', { name: /Model calls/ });
  await expect(models).toHaveAttribute('aria-rowcount', String(CALLS + 1), { timeout: RENDER_TIMEOUT });

  await view.getByRole('button', { name: 'Next difference' }).click();
  await page.keyboard.press('End');
  const last = view.getByRole('table', { name: /Tool calls/ }).locator('tr[data-verdict]').last();
  await expect(last).toBeFocused();
  await expect(last).toContainText(`TC-${CALLS - 1}`);
  await expect(last).toBeInViewport();

  await page.keyboard.press('Home');
  await expect(models.locator('tr[data-verdict]').first()).toBeFocused();
  expect(await mountedElements(page), 'mounted elements').toBeLessThanOrEqual(MAX_ELEMENTS);
});

test('a server that answers in pages is asked for the next one only on request', async ({ page }) => {
  const total = 5_000;
  const asked: string[] = [];
  await routeDiffTab(page);
  const slice = <T,>(list: T[], url: URL) => {
    const offset = Number(url.searchParams.get('offset') ?? 0);
    return list.slice(offset, offset + Number(url.searchParams.get('limit')));
  };
  const pageOf = (url: URL, totals: Record<string, number>) => ({
    offset: Number(url.searchParams.get('offset') ?? 0), limit: Number(url.searchParams.get('limit')), totals,
  });
  // One changed model call, on the last page.
  const pairs = Array.from({ length: total }, (_, i) => ({
    changed: i === total - 1, response_changed: i === total - 1, model_call_id_a: `MC-${i}`, model_call_id_b: `MC-${i}`,
  }));
  await page.route((url) => url.pathname === '/api/diff', (route) => {
    const url = new URL(route.request().url());
    asked.push(url.searchParams.get('offset') ?? '0');
    const shown = slice(pairs, url);
    return route.fulfill({ json: {
      ...diffBody(CHANGED_EVERY),
      report: {
        run_a_id: 'run-000000', run_b_id: 'run-000001', env_changes: [], output_changes: [], model_call_pairs: shown, tool_call_pairs: [],
        first_divergence: {
          index: total - 1, index_a: total - 1, index_b: total - 1, stream: 'model_calls', event_type: 'model_call', reason: 'changed',
          aspects: ['response'], record_id_a: `MC-${total - 1}`, record_id_b: `MC-${total - 1}`, timeline: 'per_stream',
        },
      },
      summary: { changed: 1, added: 0, removed: 0 },
      sections: {
        model_calls: { aligned: total, changed: 1, added: 0, removed: 0, pairs: shown },
        tool_calls: { aligned: 0, changed: 0, added: 0, removed: 0, pairs: [] },
      },
      has_changes: true, complete: true, content_not_comparable: 0,
      page: pageOf(url, { model_calls: total, tool_calls: 0 }),
    } });
  });
  await page.route(/\/api\/runs\/run-00000[01]\b/, (route) => {
    const url = new URL(route.request().url());
    const id = url.pathname.split('/').pop()!;
    const calls = Array.from({ length: total }, (_, i) => ({ model_call_id: `MC-${i}`, 'gen_ai.request.model': 'model-x' }));
    return route.fulfill({ json: {
      run_id: id, manifest: {}, trace: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
      model_calls: slice(calls, url), page: pageOf(url, { trace: 0, model_calls: total, tool_calls: 0, lineage: 0, assets: 0 }),
    } });
  });
  await gotoDashboard(page, 'run_a=run-000000&run_b=run-000001');

  const part = page.getByTestId('comparison-part');
  await expect(part).toContainText('First 2,000 of 5,000 model calls shown.');
  await expect(part).toContainText('1 difference is in calls that are not loaded');
  await expect(page.getByRole('button', { name: 'Next difference' })).toBeDisabled();
  expect(asked).toEqual(['0']);

  await part.getByRole('button', { name: 'Load more' }).click();
  await expect(part).toContainText('First 4,000 of 5,000 model calls shown.');
  await part.getByRole('button', { name: 'Load more' }).click();
  await expect(part).toHaveCount(0);
  expect(asked).toEqual(['0', '2000', '4000']);

  await page.getByRole('button', { name: 'Next difference' }).click();
  await expect(page.locator('tr[data-current-difference]')).toContainText(`MC-${total - 1}`);
  await expect(page.locator('tr[data-current-difference]')).toBeFocused();
  await expect(page.getByTestId('pair-detail')).toContainText('model-x');
});

test(`the run picker on a ${STORE_RUNS.toLocaleString('en-US')}-run store holds one page of runs`, async ({ page }, testInfo) => {
  await routeDiffTab(page);
  await gotoDashboard(page, 'tab=diff');
  await expect(page.getByText('Recent runs')).toBeVisible();
  await settle(page);

  const elements = await mountedElements(page);
  const runPickerKeystrokeMs = await interaction(page, '[aria-label="Run A"]', 'type');
  const body = JSON.stringify({ storeRuns: STORE_RUNS, runsLoaded: RUN_PAGE, elements, runPickerKeystrokeMs });
  await testInfo.attach('diff-picker', { body, contentType: 'application/json' });
  console.log(`diff-picker ${body}`);

  // Twenty recent runs and eight suggestions, however many runs the server has.
  await expect(page.getByRole('button', { name: /^A: use / })).toHaveCount(20);
  expect(elements, 'mounted elements').toBeLessThanOrEqual(BASE_ELEMENTS);
});
