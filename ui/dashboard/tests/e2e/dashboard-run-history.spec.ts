/**
 * Choosing another run or event in the Runs view is a browser history entry:
 * Back and Forward return to it with the selection and the focus, and a reload
 * opens the same thing. Moving through a list with the keys adds one entry, not
 * one per key. On a phone the list and the open run are two steps, and neither
 * scrolls sideways.
 */
import { expect, test, type Page } from '@playwright/test';
import { RUNS, gotoDashboard, mockApi, runSearchPage, urlParam } from './fixtures/dashboard';

const TOOLS = ['read_file', 'parse_table', 'send_email', 'write_report_with_a_rather_long_tool_name'];
const capsule = (id: string) => ({
  run_id: id,
  capsule_path: `/capsules/${id}`,
  manifest: { run_id: id, model_call_count: 3, tool_call_count: TOOLS.length },
  trace: [{ span_id: 'S0', name: 'nova.capture', started_at: '2026-07-22T10:00:00Z', duration_ms: 9_000 }],
  model_calls: [{
    model_call_id: 'M1', 'gen_ai.request.model': 'model-x', status: 'success', started_at: '2026-07-22T10:00:00Z', duration_ms: 500,
  }],
  tool_calls: TOOLS.map((tool_name, i) => ({
    tool_call_id: `T${i + 1}`, tool_name, status: i === 2 ? 'error' : 'success',
    started_at: `2026-07-22T10:00:0${i + 1}Z`, duration_ms: 200, agent_call_id: 'M1',
  })),
  lineage: [], assets: [], inputs: [], outputs: [],
});

const row = (page: Page, i: number) => page.getByRole('button', { name: new RegExp(`python job_${i}\\.py`) });
const events = (page: Page) => page.getByRole('listbox', { name: 'Run events in recorded order' });
const selected = (page: Page) => events(page).getByRole('option', { selected: true });
const detail = (page: Page) => page.getByRole('region', { name: 'Run detail' });
const opened = (page: Page, id: string) => detail(page).locator('header h2').filter({ hasText: id });
const entries = (page: Page) => page.evaluate(() => window.history.length);

test.beforeEach(async ({ page }) => {
  await mockApi(page, Object.fromEntries(
    ['run-001', 'run-002', 'run-003'].map((id) => [`/api/runs/${id}`, { body: capsule(id) }]),
  ));
});

test('Back and Forward return to the run and the event, with focus', async ({ page }) => {
  await gotoDashboard(page, 'tab=runs&run=run-001&view=events');
  await events(page).getByRole('option', { name: /parse_table/ }).click();
  await expect.poll(() => urlParam(page, 'event')).toBe('tool:T2');
  await expect(events(page)).toBeFocused();

  await row(page, 2).click();
  await expect(opened(page, 'run-002')).toBeVisible();
  await expect.poll(() => urlParam(page, 'event')).toBeNull();
  await expect(row(page, 2)).toBeFocused();

  await page.goBack();
  await expect(opened(page, 'run-001')).toBeVisible();
  await expect(selected(page)).toContainText('parse_table');
  await expect(row(page, 1)).toBeFocused();

  await page.goForward();
  await expect(opened(page, 'run-002')).toBeVisible();
  await expect(row(page, 2)).toBeFocused();

  // From inside the event list, Back lands in the event list.
  await events(page).focus();
  await page.goBack();
  await expect(opened(page, 'run-001')).toBeVisible();
  await expect(selected(page)).toContainText('parse_table');
  await expect(events(page)).toBeFocused();
});

test.describe('a filter change while a failed event is read', () => {
  const chip = (page: Page, name: string) =>
    page.getByRole('group', { name: 'Run status' }).getByRole('button', { name, exact: true });
  const hidden = (page: Page) => detail(page).getByText(/The current filter hides this run/);

  test.beforeEach(async ({ page }) => {
    // The server's answer per status: run-001 is an error, the others succeeded.
    await page.route((url) => url.pathname === '/api/runs/search', (route) => {
      const status = new URL(route.request().url()).searchParams.get('status');
      const items = RUNS.filter((r) => !status || status === (r.run_id === 'run-001' ? 'error' : 'success'));
      return route.fulfill({ json: runSearchPage({ items }) });
    });
    await gotoDashboard(page, 'tab=runs&run=run-001&view=events');
    await events(page).getByRole('option', { name: /read_file/ }).click();
    await page.getByRole('button', { name: 'Jump to first failure' }).click();
    await expect.poll(() => urlParam(page, 'event')).toBe('tool:T3');
    await expect(selected(page)).toContainText('send_email');
  });

  test('keeps the event when the run stays in the list, and through Back and Forward', async ({ page }) => {
    await chip(page, 'error').click();
    await expect(row(page, 2)).toHaveCount(0);
    await expect(row(page, 1)).toBeVisible();
    const reading = async (status: string | null) => {
      await expect.poll(() => ['run', 'event', 'status'].map((k) => urlParam(page, k)))
        .toEqual(['run-001', 'tool:T3', status]);
      await expect(opened(page, 'run-001')).toBeVisible();
      await expect(selected(page)).toContainText('send_email');
      await expect(hidden(page)).toHaveCount(0);
    };
    await reading('error');
    await page.goBack();
    await expect(row(page, 2)).toBeVisible();
    await reading(null);
    await page.goForward();
    await expect(row(page, 2)).toHaveCount(0);
    await reading('error');
  });

  test('a reload keeps the view, the filter, the run and the event, and Back still undoes the filter', async ({ page }) => {
    await chip(page, 'error').click();
    await expect(row(page, 2)).toHaveCount(0);
    await page.reload();
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Runs');
    await expect(chip(page, 'error')).toHaveAttribute('aria-pressed', 'true');
    await expect(row(page, 1)).toBeVisible();
    await expect(row(page, 2)).toHaveCount(0);
    await expect(opened(page, 'run-001')).toBeVisible();
    await expect(selected(page)).toContainText('send_email');
    expect(['tab', 'run', 'view', 'event', 'status'].map((k) => urlParam(page, k)))
      .toEqual(['runs', 'run-001', 'events', 'tool:T3', 'error']);

    await page.goBack();
    await expect(chip(page, 'all')).toHaveAttribute('aria-pressed', 'true');
    await expect(row(page, 2)).toBeVisible();
    await expect(selected(page)).toContainText('send_email');
  });

  test('says that the filter hides the run, and keeps showing that run and event', async ({ page }) => {
    await chip(page, 'success').click();
    await expect(row(page, 1)).toHaveCount(0);
    await expect(row(page, 2)).toBeVisible();
    await expect(hidden(page)).toBeVisible();
    await expect(opened(page, 'run-001')).toBeVisible();
    await expect(selected(page)).toContainText('send_email');
    expect([urlParam(page, 'run'), urlParam(page, 'event')]).toEqual(['run-001', 'tool:T3']);

    await page.goBack();
    await expect(row(page, 1)).toBeVisible();
    await expect(hidden(page)).toHaveCount(0);
    await expect(selected(page)).toContainText('send_email');

    await page.goForward();
    await expect(hidden(page)).toBeVisible();
    await expect(selected(page)).toContainText('send_email');
    expect(urlParam(page, 'status')).toBe('success');
  });
});

test('keys through the events add one entry, and Back returns to the event chosen before', async ({ page }) => {
  await gotoDashboard(page, 'tab=runs&run=run-001&view=events');
  await events(page).getByRole('option', { name: /model-x/ }).click();
  await expect.poll(() => urlParam(page, 'event')).toBe('model:M1');
  const before = await entries(page);
  for (const key of ['ArrowDown', 'ArrowDown', 'End']) await page.keyboard.press(key);
  await expect.poll(() => urlParam(page, 'event')).toBe('tool:T4');
  expect(await entries(page)).toBe(before + 1);

  await page.goBack();
  await expect(selected(page)).toContainText('model-x');
  await expect(events(page)).toBeFocused();
});

test('Back and Forward between the calls of the trace take the focus along', async ({ page }) => {
  await gotoDashboard(page, 'tab=runs&run=run-001&view=trace');
  const call = (name: RegExp) => detail(page).getByRole('button', { name });
  await call(/read_file/).click();
  await call(/parse_table/).click();
  await expect.poll(() => urlParam(page, 'event')).toBe('tool:T2');

  await page.goBack();
  await expect(call(/read_file/)).toHaveAttribute('aria-current', 'true');
  await expect(call(/read_file/)).toBeFocused();
  await page.goForward();
  await expect(call(/parse_table/)).toBeFocused();
});

test('a reload opens the same run and event, and Back still works after it', async ({ page }) => {
  await gotoDashboard(page, 'tab=runs&run=run-001&view=events');
  await events(page).getByRole('option', { name: /parse_table/ }).click();
  await events(page).getByRole('option', { name: /read_file/ }).click();
  await expect.poll(() => urlParam(page, 'event')).toBe('tool:T1');

  await page.reload();
  await expect(opened(page, 'run-001')).toBeVisible();
  await expect(selected(page)).toContainText('read_file');
  await page.goBack();
  await expect(selected(page)).toContainText('parse_table');
});

test('a run chosen in the command palette is an entry too', async ({ page }) => {
  await gotoDashboard(page, 'tab=runs&run=run-001');
  await expect(opened(page, 'run-001')).toBeVisible();
  await page.keyboard.press('Control+k');
  const palette = page.getByRole('dialog', { name: 'Command palette' });
  await palette.getByRole('combobox', { name: 'Search commands' }).fill('run-002');
  await palette.getByRole('option', { name: /^Run run-002\b/ }).click();
  await expect(opened(page, 'run-002')).toBeVisible();
  await page.goBack();
  await expect(opened(page, 'run-001')).toBeVisible();
});

test('says that the manifest declares other call counts than were read', async ({ page }) => {
  await gotoDashboard(page, 'tab=runs&run=run-001');
  await expect(page.getByRole('note', { name: 'Call counts differ' }))
    .toContainText('The manifest declares 3 model calls; 1 was read from model-calls.jsonl.');
});

/** Elements that a user could scroll sideways: the page, the view and the open run. */
const sideways = (page: Page) => page.evaluate(() =>
  [document.documentElement, document.getElementById('main-content'), document.getElementById('run-detail')]
    .filter((el): el is HTMLElement => !!el && el.scrollWidth > el.clientWidth + 1)
    .map((el) => `${el.id || el.tagName}: ${el.scrollWidth} > ${el.clientWidth}`));

for (const width of [390, 320]) {
  test(`at ${width}px the list and the run are two steps, with focus and no sideways scroll`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await gotoDashboard(page, 'tab=runs');
    await expect(row(page, 1)).toBeVisible();
    await expect(detail(page)).toBeHidden();
    expect(await sideways(page), 'list').toEqual([]);

    await row(page, 1).focus();
    await page.keyboard.press('Enter');
    await expect(opened(page, 'run-001')).toBeVisible();
    await expect(row(page, 1)).toBeHidden();
    await expect(detail(page)).toBeFocused();
    // The way back is the first stop.
    await page.keyboard.press('Tab');
    const back = page.getByRole('button', { name: 'Back to runs' });
    await expect(back).toBeFocused();

    for (const view of ['Inspect', 'Trace', 'Events', 'Integrity']) {
      await page.getByRole('tablist', { name: 'Run detail view' }).getByRole('tab', { name: view }).click();
      await expect(page.getByRole('tab', { name: view, exact: true })).toHaveAttribute('aria-selected', 'true');
      expect(await sideways(page), view).toEqual([]);
    }

    await back.focus();
    await page.keyboard.press('Enter');
    await expect(row(page, 1)).toBeFocused();
    await expect(detail(page)).toBeHidden();

    // The browser's own Back opens the run again, and Forward the list.
    await page.goBack();
    await expect(opened(page, 'run-001')).toBeVisible();
    await expect(detail(page).locator(':focus').or(detail(page).and(page.locator(':focus')))).toHaveCount(1);
    await page.goForward();
    await expect(row(page, 1)).toBeFocused();
  });
}

for (const width of [390, 1440]) {
  test(`an open run leads to its evidence and to a comparison, and Back keeps run and event: ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await gotoDashboard(page, 'tab=runs&run=run-002&view=events&event=tool%3AT2');
    await expect(selected(page)).toContainText('parse_table');

    const back = async () => {
      await page.goBack();
      await expect(opened(page, 'run-002')).toBeVisible();
      await expect(selected(page)).toContainText('parse_table');
      expect(urlParam(page, 'event')).toBe('tool:T2');
    };

    await page.getByRole('link', { name: 'Evidence of this run' }).focus();
    await page.keyboard.press('Enter');
    await expect(page.getByRole('textbox', { name: 'Run ID' })).toHaveValue('run-002');
    await expect(page.getByRole('main')).toBeFocused();
    expect(urlParam(page, 'tab')).toBe('evidence');
    expect(urlParam(page, 'run')).toBe('run-002');
    await back();

    await page.getByRole('link', { name: 'Compare with another run' }).click();
    await expect.poll(() => urlParam(page, 'tab')).toBe('diff');
    await expect(page.getByRole('main')).toBeFocused();
    expect(urlParam(page, 'run_a')).toBe('run-002');
    expect(urlParam(page, 'run_b')).toBeNull();
    await expect(page.getByLabel('Run A', { exact: true })).toHaveValue('run-002');
    await expect(page.getByLabel('Run B', { exact: true })).toHaveValue('');
    await back();
  });
}

for (const width of [390, 1440]) {
  test(`Home opens the chosen run, and Back returns the focus to its button: ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await gotoDashboard(page);
    const open = (id: string) => page.getByRole('button', { name: new RegExp(`^Open run ${id},`) });

    for (const [id, key] of [['run-002', 'Enter'], ['run-003', 'Space']] as const) {
      await open(id).focus();
      await page.keyboard.press(key);
      await expect.poll(() => urlParam(page, 'run')).toBe(id);
      await expect(opened(page, id)).toBeVisible();
      await expect(page.getByRole('main')).toBeFocused();

      await page.goBack();
      await expect.poll(() => urlParam(page, 'run')).toBeNull();
      await expect(open(id)).toBeFocused();

      await page.goForward();
      await expect(opened(page, id)).toBeVisible();
      await page.goBack();
      await expect(open(id)).toBeVisible();
    }

    await page.getByRole('button', { name: 'View all →' }).click();
    await expect.poll(() => urlParam(page, 'tab')).toBe('runs');
    expect(urlParam(page, 'run')).toBeNull();
    await expect(detail(page).locator('header h2')).toHaveCount(0); // no run is chosen
  });
}

test('at 1440px the run list, the event list and the event detail are side by side', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await gotoDashboard(page, 'tab=runs&run=run-001&view=events');
  const eventDetail = page.getByRole('region', { name: 'Event detail' });
  await expect(eventDetail).toBeVisible();
  const [runs, list, one] = await Promise.all([row(page, 1), events(page), eventDetail]
    .map(async (pane) => (await pane.boundingBox())!));
  // Each pane starts where the one before it has ended, and all three share a height band.
  expect(list.x).toBeGreaterThanOrEqual(runs.x + runs.width);
  expect(one.x).toBeGreaterThanOrEqual(list.x + list.width);
  expect(Math.max(runs.y, list.y, one.y)).toBeLessThan(900);
  expect(one.y).toBeLessThan(list.y + list.height);
  expect(list.y).toBeLessThan(one.y + one.height);
});
