/**
 * Accessibility and keyboard checks of the Diff tab: the two-run view with its
 * field detail and trace comparison, and the three-to-five-run table (#280).
 *
 * The other axe specs only load the Diff tab empty, so none of them sees a
 * result. axe runs here with `target-size` on and no suppression. This is an
 * automated check of these states, not a conformance claim.
 */
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { WINDOW_ROWS } from '../../src/components/diff/collapseRows';
import { mockApi, gotoDashboard } from './fixtures/dashboard';

const ZERO = { a: { model_calls: 0, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } };

/** MC-1 unchanged, then `changed` changed pairs, one call added and one tool call removed. */
function diffBody(a: string, b: string, changed = 1) {
  const ids = Array.from({ length: changed }, (_, i) => `MC-${i + 2}`);
  return {
    run_a_id: a,
    run_b_id: b,
    report: {
      run_a_id: a,
      run_b_id: b,
      env_changes: [{ field: 'python', before: '3.12.1', after: '3.12.4', severity: 'minor' }],
      model_call_pairs: [
        { changed: false, model_call_id_a: 'MC-1', model_call_id_b: 'MC-1' },
        ...ids.map((id) => ({ changed: true, response_changed: true, model_call_id_a: id, model_call_id_b: id })),
        { added: true, model_call_id_b: 'MC-new' },
      ],
      tool_call_pairs: [{ removed: true, tool_name: 'fetch', tool_call_id_a: 'TC-1' }],
      output_changes: [],
      skipped_malformed_lines: ZERO,
      first_divergence: {
        index: 1, index_a: 1, index_b: 1, stream: 'model_calls', event_type: 'model_call',
        reason: 'changed', aspects: ['response'], record_id_a: 'MC-2', record_id_b: 'MC-2',
        timeline: 'per_stream',
      },
    },
    summary: { changed: changed + 1, added: 1, removed: 1 },
    sections: {},
    has_changes: true,
    skipped_malformed_lines: ZERO,
  };
}

const capsule = (runId: string, ms: number) => ({
  run_id: runId,
  manifest: { run_id: runId, status: 'success' },
  model_calls: ['MC-1', 'MC-2', 'MC-new'].map((id, i) => ({
    started_at: `2026-01-01T10:00:0${i * 2}.000+00:00`,
    model_call_id: id, 'gen_ai.request.model': 'model-x', status: 'success', latency_ms: ms,
    'gen_ai.request.messages': [{ role: 'user', content: `summarise the report of ${runId} for the team` }],
    'gen_ai.response.choices': [{ index: 0, message: { role: 'assistant', content: `Summary ${ms}. ${'unchanged words '.repeat(40)}` } }],
  })),
  tool_calls: [{ tool_call_id: 'TC-1', tool_name: 'fetch', status: 'success', started_at: '2026-01-01T10:00:01.000+00:00' }],
  trace: [
    { span_id: 's1', name: 'root', duration_ms: ms * 4 },
    { span_id: 's2', parent_span_id: 's1', name: 'model_call', duration_ms: ms },
  ],
});

/** `/api/diff` answers for exactly the pair asked for, as the server would. */
async function mockDiff(page: Page, changed = 1) {
  await mockApi(page, {
    '/api/runs/run-001': { body: capsule('run-001', 100) },
    '/api/runs/run-002': { body: capsule('run-002', 900) },
  });
  await page.route((url) => url.pathname === '/api/diff', (route) => {
    const q = new URL(route.request().url()).searchParams;
    return route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify(diffBody(q.get('run_a') ?? '', q.get('run_b') ?? '', changed)),
    });
  });
}

async function violations(page: Page) {
  // Some `transition-colors` elements are mid-fade right after a theme or state change.
  await page.addStyleTag({ content: '*, *::before, *::after { transition: none !important; }' });
  const results = await new AxeBuilder({ page }).options({ rules: { 'target-size': { enabled: true } } }).analyze();
  return results.violations.map((v) => ({
    id: v.id,
    impact: v.impact,
    targets: v.nodes.slice(0, 6).map((n) => `${n.target.join(' ')} -- ${n.failureSummary}`),
  }));
}

const PAIR = 'tab=diff&run_a=run-001&run_b=run-002';
const runIds = (n: number) => `run_ids=${Array.from({ length: n }, (_, i) => `run-00${i + 1}`).join(',')}`;
const multiTable = (page: Page, n: number) => page.getByRole('region', { name: `Aligned comparison of ${n} runs` });

/** The pair view with everything it can open. */
async function openPairView(page: Page) {
  await expect(page.getByTestId('pair-detail')).toBeVisible();
  await page.getByRole('button', { name: 'Show run A record as stored' }).click();
  await page.getByRole('button', { name: 'Show word differences' }).click();
  await expect(page.getByTestId('word-diff').locator('del').first()).toBeVisible();
  await page.getByRole('button', { name: /Trace comparison/ }).click();
  await expect(page.getByText(/Spans matched by tree path/)).toBeVisible();
  await openTimeline(page);
}

async function openTimeline(page: Page) {
  await page.getByRole('button', { name: 'Show calls in time order' }).click();
  await expect(page.getByRole('region', { name: 'Calls in time order' }).getByRole('table')).toBeVisible();
}

for (const theme of ['light', 'dark'] as const) {
  test.describe(`${theme} theme`, () => {
    test.beforeEach(async ({ page }) => {
      await page.emulateMedia({ colorScheme: theme, reducedMotion: 'reduce' });
      await page.addInitScript((t) => {
        try { localStorage.setItem('novafabric.theme', t); } catch { /* storage unavailable */ }
      }, theme);
      await mockDiff(page);
    });

    test('the two-run view with its detail and trace has no axe violation', async ({ page }) => {
      await gotoDashboard(page, PAIR);
      await openPairView(page);
      expect(await violations(page)).toEqual([]);
    });

    for (const n of [3, 5]) {
      test(`the table of ${n} runs has no axe violation`, async ({ page }) => {
        await gotoDashboard(page, runIds(n));
        await expect(multiTable(page, n).getByRole('button', { name: `Open pair: baseline and run ${n}` })).toBeVisible();
        await expect(page.getByText(/diffing…|comparing…/)).toHaveCount(0);
        await openTimeline(page);
        expect(await violations(page)).toEqual([]);
      });
    }
  });
}

/** Content wider than its box must be scrollable, not clipped, and the page must not scroll sideways. */
for (const width of [640, 390, 320] as const) {
  test(`reflow at ${width}px: results neither scroll the page sideways nor clip the trace`, async ({ page }) => {
    await page.setViewportSize({ width, height: 700 });
    await mockDiff(page);
    const pageFits = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

    await gotoDashboard(page, PAIR);
    await openPairView(page);
    expect(await pageFits()).toBeLessThanOrEqual(1);
    const clipped = await page.getByRole('table', { name: 'Span durations' }).evaluate((table) => {
      for (let el: Element | null = table; el; el = el.parentElement) {
        const overflow = getComputedStyle(el).overflowX;
        if (el.scrollWidth > el.clientWidth + 1 && (overflow === 'hidden' || overflow === 'clip')) return true;
        if (overflow === 'auto' || overflow === 'scroll') return false;
      }
      return false;
    });
    expect(clipped).toBe(false);
    // The table may scroll in its box; the fields opened in it are as wide as what is in view.
    const fields = await page.getByTestId('pair-detail').first().evaluate((el) => {
      const scroller = el.closest('.overflow-x-auto')!;
      return el.getBoundingClientRect().width - scroller.clientWidth;
    });
    expect(fields).toBeLessThanOrEqual(1);
    // The counts of the structural diff were cut off at the right edge.
    const removed = page.locator('header').filter({ has: page.getByRole('heading', { name: 'Structural diff' }) }).getByText('removed', { exact: true });
    const box = (await removed.boundingBox())!;
    expect(box.x + box.width).toBeLessThanOrEqual(width);

    await gotoDashboard(page, runIds(5));
    await expect(multiTable(page, 5)).toBeVisible();
    expect(await pageFits()).toBeLessThanOrEqual(1);
  });
}

test('keyboard: a suggestion can be chosen, and leaving the field closes the list', async ({ page }) => {
  await mockDiff(page);
  await gotoDashboard(page, 'tab=diff');
  const runA = page.getByLabel('Run A', { exact: true });
  const list = page.getByRole('listbox', { name: 'Suggestions' });
  const options = list.getByRole('option');
  await expect(runA).not.toHaveValue('');
  await runA.fill('run-00');
  await expect(runA).toHaveAttribute('aria-expanded', 'true');
  await page.keyboard.press('ArrowDown');
  await expect(options.first()).toHaveAttribute('aria-selected', 'true');
  // The open list, with an option highlighted: no other axe run sees this state.
  expect(await violations(page)).toEqual([]);
  const chosen = await options.first().innerText();
  await page.keyboard.press('Enter');
  await expect(runA).toHaveValue(chosen);
  await expect(runA).toBeFocused();
  await expect(list).toHaveCount(0);

  await runA.fill('run-00');
  await expect(list).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(list).toHaveCount(0);
  await expect(runA).toBeFocused();

  await page.keyboard.press('ArrowDown');
  await expect(list).toBeVisible();
  // Back, not on: the next field is a suggestion field too and opens its own list.
  await page.keyboard.press('Shift+Tab');
  await expect(list).toHaveCount(0);
});

test('keyboard: run choices have names and say which one is chosen', async ({ page }) => {
  await mockDiff(page);
  await gotoDashboard(page, 'tab=diff');
  const useAsB = page.getByRole('button', { name: /^B: use .+ run-003 as run B$/ });
  await expect(useAsB).toHaveAttribute('aria-pressed', 'false');
  await useAsB.focus();
  await page.keyboard.press('Enter');
  await expect(useAsB).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByLabel('Run B', { exact: true })).toHaveValue('run-003');
});

test('keyboard: the trace comparison and each run card say whether they are open', async ({ page }) => {
  await mockDiff(page);
  await gotoDashboard(page, PAIR);
  const trace = page.getByRole('button', { name: /Trace comparison/ });
  await expect(trace).toHaveAttribute('aria-expanded', 'false');
  await trace.focus();
  await page.keyboard.press('Enter');
  await expect(trace).toHaveAttribute('aria-expanded', 'true');
  await expect(page.getByRole('table', { name: 'Span durations' }).getByRole('row')).toHaveCount(3);

  await gotoDashboard(page, runIds(3));
  const card = page.getByRole('button', { name: /^vs run-002/ });
  await expect(card).toHaveAttribute('aria-expanded', 'true');
  await card.focus();
  await page.keyboard.press('Enter');
  await expect(card).toHaveAttribute('aria-expanded', 'false');
});

test('keyboard: the table of runs announces its answers and keeps focus when a control leaves', async ({ page }) => {
  await mockDiff(page, WINDOW_ROWS + 5);
  await gotoDashboard(page, runIds(3));
  const table = multiTable(page, 3);
  await expect(page.getByRole('status').filter({ hasText: '2 of 2 runs compared with the baseline.' })).toBeAttached();

  // The last "Show more" takes its own row with it.
  const more = table.getByRole('button', { name: /more model call rows/ });
  await more.focus();
  await page.keyboard.press('Enter');
  await expect(more).toHaveCount(0);
  await expect(table.getByRole('group', { name: 'Runs side by side' })).toBeFocused();

  await table.getByRole('button', { name: 'Open pair: baseline and run 3' }).focus();
  await page.keyboard.press('Enter');
  await expect(page.getByTestId('aligned-diff')).toBeVisible();
  await expect(page.getByRole('main')).toBeFocused();

  await page.goBack();
  const back = page.getByRole('button', { name: '2-run mode' });
  await back.focus();
  await page.keyboard.press('Enter');
  await expect(table).toHaveCount(0);
  await expect(page.getByRole('main')).toBeFocused();
});
