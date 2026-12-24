/**
 * The run inspector's Trace view on one run with 5,000 calls, in a real browser
 * against a mocked server. The Waterfall and the Thread draw only the rows in
 * view; this checks, with real layout and scrolling, what the unit tests cannot
 * (tests/unit/trace-windowed-rows.test.tsx has the rest):
 *
 * - the page stays small, at the top and after scrolling;
 * - keys, find, a link and "Jump to first failure" bring a far row into view,
 *   although the Thread's rows are measured only once they are drawn;
 * - the Waterfall's ruler stays above its bars, beside the scroll bar.
 *
 * Counts and positions, not times.
 */
import { test, expect, type Locator, type Page } from '@playwright/test';
import { gotoDashboard, mockApi } from './fixtures/dashboard';
import { BROWSER_BUDGET, largeCapsule, mountedElements, routeRunSearch, settle } from './fixtures/scale';

const CALLS = BROWSER_BUDGET.fixture.eventsInOneCapsule;
const RUN = 'run-000000';
/** Whole page. Every row of the Waterfall alone would be more than 30,000 elements. */
const MAX_ELEMENTS = 5_000;
const MAX_ROWS = 60;

async function openTrace(page: Page, event = ''): Promise<void> {
  const capsule = {
    ...largeCapsule(RUN, CALLS),
    trace: [{ span_id: 'S0', name: 'nova.capture', started_at: '2026-01-01T00:00:00Z', duration_ms: CALLS * 1_500 }],
  };
  await mockApi(page, { [`/api/runs/${RUN}`]: { body: capsule } });
  await routeRunSearch(page, 100, 50);
  await gotoDashboard(page, `tab=runs&run=${RUN}&view=trace${event && `&event=${encodeURIComponent(event)}`}`);
  await expect(page.getByTestId('trace-window')).toBeVisible();
  await settle(page);
}

const box = (page: Page) => page.getByTestId('trace-window');
const rows = (page: Page) => box(page).getByRole('listitem');

/** Inside the scroll box, not only in the page: rows outside it are drawn too. */
async function expectInBox(page: Page, row: Locator): Promise<void> {
  await expect(row).toBeInViewport();
  await expect.poll(async () => {
    const [outer, inner] = [await box(page).boundingBox(), await row.boundingBox()];
    return !!outer && !!inner && inner.y >= outer.y - 1 && inner.y + inner.height <= outer.y + outer.height + 1;
  }).toBe(true);
}

const focusedRow = (page: Page) => rows(page).filter({ has: page.locator(':focus') });

for (const tab of ['Waterfall', 'Thread'] as const) {
  const total = tab === 'Waterfall' ? CALLS + 1 : CALLS;

  test.describe(`${tab} with ${CALLS.toLocaleString('en-US')} calls`, () => {
    test.beforeEach(async ({ page }) => {
      test.setTimeout(120_000);
      await openTrace(page);
      if (tab === 'Thread') await page.getByRole('button', { name: 'Thread', exact: true }).click();
      await expect(rows(page).first()).toHaveAttribute('aria-setsize', String(total));
    });

    test('mounts a bounded page at the top, in the middle and at the end', async ({ page }) => {
      for (const part of [0, 0.5, 1]) {
        await box(page).evaluate((el, at) => { el.scrollTop = at * el.scrollHeight; }, part);
        await settle(page);
        expect(await rows(page).count(), 'drawn rows').toBeLessThanOrEqual(MAX_ROWS);
        expect(await rows(page).count(), 'drawn rows').toBeGreaterThan(3);
        const elements = await mountedElements(page);
        console.log(`trace-scale ${tab} at ${part}: ${elements} elements`);
        expect(elements, 'mounted elements').toBeLessThanOrEqual(MAX_ELEMENTS);
      }
    });

    test('moves by key to rows that were not drawn, and keeps the focused one in view', async ({ page }) => {
      await rows(page).first().getByRole('button').first().focus();
      await page.keyboard.press('End');
      await expect(focusedRow(page)).toHaveAttribute('aria-posinset', String(total));
      await expectInBox(page, focusedRow(page));
      await page.keyboard.press('PageUp');
      await expect(focusedRow(page)).not.toHaveAttribute('aria-posinset', String(total));
      await expectInBox(page, focusedRow(page));
      await page.keyboard.press('Home');
      await expect(focusedRow(page)).toHaveAttribute('aria-posinset', '1');
      for (let i = 0; i < 40; i++) await page.keyboard.press('ArrowDown');
      await expect(focusedRow(page)).toHaveAttribute('aria-posinset', '41');
      await expectInBox(page, focusedRow(page));
    });

    test('keeps the focused row while it is scrolled out of view', async ({ page }) => {
      await rows(page).first().getByRole('button').first().focus();
      await box(page).evaluate((el) => { el.scrollTop = el.scrollHeight / 2; });
      await settle(page);
      await expect(focusedRow(page)).toHaveAttribute('aria-posinset', '1');
      await page.keyboard.press('ArrowDown');
      await expect(focusedRow(page)).toHaveAttribute('aria-posinset', '2');
      await expectInBox(page, focusedRow(page));
    });

    test('finds text in rows that are not drawn', async ({ page }) => {
      const find = page.getByRole('searchbox', { name: 'Find in trace' });
      const status = page.getByTestId('trace-find-status');
      await find.fill('tool_8');
      await expect(status).toContainText(/^1 of \d+/);
      await find.press('Shift+Enter');
      const found = box(page).locator('[data-found]');
      await expect(found).toContainText('tool_8');
      await expectInBox(page, found);
      expect(Number(await found.getAttribute('aria-posinset'))).toBeGreaterThan(CALLS / 2);
      await expect(find).toBeFocused();
      expect(new URL(page.url()).searchParams.get('event') ?? '').toBe('');
    });

    test('jumps to the first failure, which is in view, focused and in the URL', async ({ page }) => {
      await page.getByRole('button', { name: 'Jump to first failure' }).click();
      const current = box(page).locator('[aria-current="true"]');
      await expect(current).toBeFocused();
      await expectInBox(page, current);
      await expect.poll(() => new URL(page.url()).searchParams.get('event')).toBeTruthy();
    });
  });
}

test('a link to a call far down opens the Waterfall on it', async ({ page }) => {
  test.setTimeout(120_000);
  await openTrace(page);
  // Take the key from the page itself: select the last call, then load the link.
  await rows(page).first().getByRole('button').first().focus();
  await page.keyboard.press('End');
  await page.keyboard.press('Enter');
  await expect.poll(() => new URL(page.url()).searchParams.get('event')).toBeTruthy();
  const link = page.url();
  await page.goto('about:blank');
  await page.goto(link);
  // `has` looks inside the row, so its locator must not start at the box around the rows.
  const current = page.locator('[aria-current="true"]');
  await expect(rows(page).filter({ has: current })).toHaveAttribute('aria-posinset', String(CALLS + 1));
  await expectInBox(page, box(page).locator(current));
});

test('the ruler lines up with the bars beside the scroll bar', async ({ page }) => {
  await openTrace(page);
  const bar = (await rows(page).first().locator('div[title^="nova.capture"]').boundingBox())!;
  const start = (await page.getByTitle('0ms', { exact: true }).first().boundingBox())!;
  const end = (await page.getByTitle(`${CALLS * 1_500}ms`, { exact: true }).last().boundingBox())!;
  // A tick label is centred on its place.
  expect(Math.abs(start.x + start.width / 2 - bar.x)).toBeLessThanOrEqual(3);
  expect(Math.abs(end.x + end.width / 2 - (bar.x + bar.width))).toBeLessThanOrEqual(3);
});

/**
 * The same run from a server that pages, as `nova serve` does: the Trace view
 * opens on the first 1,000 records of each kind and reads on only when asked, or
 * to find a linked call. The figures of the whole run ("before") and of the first
 * part ("after") are printed; only counts are checked, never times.
 */
test.describe('a run read in parts', () => {
  const FIRST = 1_000;
  const capsule = {
    ...largeCapsule(RUN, CALLS),
    trace: [{ span_id: 'S0', name: 'nova.capture', started_at: '2026-01-01T00:00:00Z', duration_ms: CALLS * 1_500 }],
  };
  const LISTS = ['trace', 'model_calls', 'transport_model_calls', 'tool_calls', 'lineage', 'assets'] as const;
  const models = capsule.model_calls.length;
  const tools = capsule.tool_calls.length;
  type Reads = { offsets: number[]; bytes: number };

  /** Opens the trace; `paged` false answers with the whole run whatever is asked. */
  async function open(page: Page, paged: boolean, event = ''): Promise<Reads & { shownMs: number }> {
    const reads: Reads = { offsets: [], bytes: 0 };
    await mockApi(page, {});
    await page.route(url => url.pathname === `/api/runs/${RUN}`, route => {
      const query = new URL(route.request().url()).searchParams;
      const [offset, limit] = [Number(query.get('offset') ?? 0), Number(query.get('limit') ?? CALLS)];
      const lists = capsule as unknown as Record<string, unknown[] | undefined>;
      const body = JSON.stringify(!paged ? capsule : {
        ...capsule,
        ...Object.fromEntries(LISTS.map(name => [name, (lists[name] ?? []).slice(offset, offset + limit)])),
        page: { offset, limit, totals: Object.fromEntries(LISTS.map(name => [name, (lists[name] ?? []).length])) },
      });
      reads.offsets.push(offset);
      reads.bytes += Buffer.byteLength(body);
      return route.fulfill({ status: 200, contentType: 'application/json', body });
    });
    await routeRunSearch(page, 100, 50);
    const start = Date.now();
    await gotoDashboard(page, `tab=runs&run=${RUN}&view=trace${event && `&event=${encodeURIComponent(event)}`}`);
    await expect(rows(page).first()).toBeVisible();
    const shownMs = Date.now() - start;
    await settle(page);
    return Object.assign(reads, { shownMs });
  }

  test.beforeEach(() => { test.setTimeout(120_000); });

  for (const [name, paged] of [['before: whole run', false], ['after: first part', true]] as const) {
    test(`figures, ${name}`, async ({ page }) => {
      const reads = await open(page, paged);
      const loaded = Number(await rows(page).first().getAttribute('aria-setsize'));
      console.log(`trace-paging ${JSON.stringify({
        name, calls: CALLS, requests: reads.offsets.length, bytes: reads.bytes, rowsLoaded: loaded,
        elements: await mountedElements(page), pageOpenToRowsMs: reads.shownMs,
      })}`);
      expect(reads.offsets).toEqual([0]);
      expect(loaded).toBe(paged ? 2 * FIRST + 1 : CALLS + 1);
    });
  }

  test('says what is loaded, and loads the rest on request with the selection kept', async ({ page }) => {
    const reads = await open(page, true, 'tool:tc-10');
    const notice = page.getByTestId('trace-part');
    await expect(notice).toContainText(`the first 1,000 of ${models.toLocaleString('en-US')} model calls`);
    await expect(notice).toContainText(`the first 1,000 of ${tools.toLocaleString('en-US')} tool calls`);
    await notice.getByRole('button', { name: 'Load more' }).click();
    await expect(notice).toHaveCount(0);
    await expect(rows(page).first()).toHaveAttribute('aria-setsize', String(CALLS + 1));
    expect(reads.offsets).toEqual([0, FIRST]);
    // The button left with the last part: the focus stays in the run.
    await expect(page.getByRole('region', { name: 'Run detail' })).toBeFocused();
    await expect(box(page).locator('[aria-current="true"]')).toHaveCount(1);
    expect(new URL(page.url()).searchParams.get('event')).toBe('tool:tc-10');
  });

  test('a link to a call in a later part reads on, opens on it and shows it', async ({ page }) => {
    const reads = await open(page, true, `model:mc-${models - 1}`);
    const current = page.locator('[aria-current="true"]');
    await expect(rows(page).filter({ has: current })).toHaveCount(1);
    await expectInBox(page, box(page).locator(current));
    await expect(page.getByTestId('trace-not-drawn')).toHaveCount(0);
    expect(reads.offsets).toEqual([0, FIRST]);
  });
});
