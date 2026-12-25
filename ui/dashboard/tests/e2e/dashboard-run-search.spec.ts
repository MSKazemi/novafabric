/**
 * Runs → Search inside runs: the stored text of runs, searched as `nova search <text>` does
 * (`GET /api/runs/search?scope=content`). What it sends, the matches it shows, the notes for
 * a cut list and partly indexed runs, each failure named, keyboard only, and opening a run.
 */
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { gotoDashboard, mockApi } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';

const ANSWER = {
  items: [
    {
      run_id: 'run-001',
      created_at: '2026-12-20T09:00:00+00:00',
      status: 'success',
      matches: [
        { stream: 'model-call-messages', ref: 'call-1', line_no: 4, snippet: '…the «api» «key» was sent to the tool…' },
        { stream: 'trace', ref: 'trace.jsonl', line_no: null, snippet: 'no <b>markup</b> «api» <img src=x onerror=alert(1)> here' },
      ],
      matches_truncated: true,
    },
    {
      run_id: 'run-002',
      created_at: null,
      status: null,
      matches: [{ stream: 'capsule-yaml', ref: 'capsule.yaml', line_no: 12, snippet: '«api» «key»' }],
      matches_truncated: false,
      seal_invalid: true,
    },
  ],
  next_cursor: null,
  total_approx: 2,
  truncated: true,
  snippet_markers: ['«', '»'],
  incomplete: true,
  partly_indexed: { total: 3, run_ids: ['run-x', 'run-y'] },
};

type Reply = { status?: number; body: unknown };

/** Answers content searches only; the run list's own search goes to the fixture. Returns the queries seen. */
async function mockContentSearch(page: Page, reply: (q: URLSearchParams) => Reply): Promise<string[]> {
  const seen: string[] = [];
  await page.route('**/api/runs/search**', (route) => {
    const url = new URL(route.request().url());
    if (url.searchParams.get('scope') !== 'content') return route.fallback();
    seen.push(url.search);
    const { status = 200, body } = reply(url.searchParams);
    return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
  });
  return seen;
}

const dialog = (page: Page) => page.getByRole('dialog', { name: /Search inside runs/ });

test('keyboard only: a search shows the matches with their notes, and a result opens the run', async ({ page }) => {
  await mockApi(page);
  const seen = await mockContentSearch(page, () => ({ body: ANSWER }));
  await gotoDashboard(page, 'tab=runs');
  // Every write from here on, but for the ticket of the run list's own live stream, which
  // the Runs tab asks for with or without this panel.
  const writes: string[] = [];
  page.on('request', (r) => {
    const path = new URL(r.url()).pathname;
    if (r.method() !== 'GET' && path.startsWith('/api/') && path !== '/api/stream-ticket') writes.push(`${r.method()} ${r.url()}`);
  });

  const entry = page.getByRole('button', { name: 'Search inside runs' });
  await entry.focus();
  await page.keyboard.press('Enter');
  const panel = dialog(page);
  await expect(panel).toBeVisible();
  // Opening sends nothing.
  expect(seen).toEqual([]);

  await panel.getByLabel('Text', { exact: true }).focus();
  await page.keyboard.type('api key');
  await expect(panel.getByTestId('content-search-command')).toHaveText("nova search 'api key'");
  await page.keyboard.press('Enter');

  const results = panel.getByRole('list', { name: 'Runs that match' });
  await expect(results.getByRole('link', { name: 'Open run run-001' })).toBeVisible();
  expect(seen).toHaveLength(1);
  const sent = new URLSearchParams(seen[0]);
  expect([sent.get('scope'), sent.get('q'), sent.get('limit'), sent.get('status'), sent.get('since')]).toEqual([
    'content', 'api key', '20', null, null,
  ]);

  // The matched words are marked with an element; the snippet is text, never markup.
  await expect(results.locator('mark')).toHaveText(['api', 'key', 'api', 'api', 'key']);
  await expect(results.locator('b, img')).toHaveCount(0);
  await expect(results).toContainText('no <b>markup</b> api <img src=x onerror=alert(1)> here');
  await expect(results).toContainText('model-call-messages:call-1:4');

  await expect(panel.getByText(/More runs match than the 20 shown/)).toBeVisible();
  await expect(panel.getByText('This run has more matches than the ones shown.')).toBeVisible();
  await expect(panel.getByRole('note', { name: 'Partly indexed runs' })).toContainText('3 runs within these filters are only partly in the index');
  await expect(results.getByText('seal invalid')).toBeVisible();
  await expect(results).toContainText('time not recorded');
  // Opening the panel and searching read only.
  expect(writes, writes.join(' | ')).toEqual([]);

  // A result opens the run; the address has no trace of the searched text.
  await results.getByRole('link', { name: 'Open run run-002' }).focus();
  await page.keyboard.press('Enter');
  await expect(panel).toHaveCount(0);
  await expect.poll(() => new URL(page.url()).searchParams.get('run')).toBe('run-002');
  expect(page.url()).not.toContain('api');

  // Back to the list: opening the panel again shows the same results without a new request.
  await page.goBack();
  await page.getByRole('button', { name: 'Search inside runs' }).click();
  await expect(dialog(page).getByRole('link', { name: 'Open run run-001' })).toBeVisible();
  expect(seen).toHaveLength(1);
});

test('the filters that are set are sent, and Esc gives the focus back to the button', async ({ page }) => {
  await mockApi(page);
  const seen = await mockContentSearch(page, () => ({ body: { ...ANSWER, items: [], total_approx: 0, truncated: false, incomplete: false, partly_indexed: { total: 0, run_ids: [] } } }));
  await gotoDashboard(page, 'tab=runs');
  const entry = page.getByRole('button', { name: 'Search inside runs' });
  await entry.click();
  const panel = dialog(page);
  await panel.getByLabel('Text', { exact: true }).fill('token');
  await panel.getByLabel('Status', { exact: true }).selectOption('failure');
  await panel.getByLabel('From', { exact: true }).fill('2026-12-01');
  await panel.getByLabel('To', { exact: true }).fill('2026-12-24');
  await panel.getByLabel('Most runs', { exact: true }).fill('50');
  await expect(panel.getByTestId('content-search-command')).toHaveText(
    'nova search token --limit 50 --since 2026-12-01 --until 2026-12-24T23:59:59.999999 --status failure',
  );
  await panel.getByRole('button', { name: 'Search', exact: true }).click();
  await expect(panel.getByText('No run matches.')).toBeVisible();
  const sent = new URLSearchParams(seen[0]);
  expect([sent.get('q'), sent.get('limit'), sent.get('status'), sent.get('since'), sent.get('until')]).toEqual([
    'token', '50', 'failure', '2026-12-01', '2026-12-24T23:59:59.999999',
  ]);

  await page.keyboard.press('Escape');
  await expect(panel).toHaveCount(0);
  await expect(entry).toBeFocused();
});

test('a refused query, a server without the index and a refused token are named, never shown as no match', async ({ page }) => {
  await mockApi(page);
  await mockContentSearch(page, (q) => {
    const text = q.get('q');
    if (text === 'bad') return { status: 400, body: { detail: 'content query failed' } };
    if (text === 'noindex') return { status: 501, body: { error: { code: 'fts5_unavailable', message: 'SQLite FTS5 is not available' } } };
    return { status: 403, body: { detail: 'the token lacks the read scope' } };
  });
  await gotoDashboard(page, 'tab=runs');
  await page.getByRole('button', { name: 'Search inside runs' }).click();
  const panel = dialog(page);
  const text = panel.getByLabel('Text', { exact: true });
  const search = panel.getByRole('button', { name: 'Search', exact: true });
  const failure = panel.getByRole('alert');

  await text.fill('bad');
  await search.click();
  await expect(failure).toHaveText('The server refused this query: content query failed.');

  await text.fill('noindex');
  await search.click();
  await expect(failure).toContainText('This server cannot search the text of runs');

  await text.fill('secret');
  await search.click();
  await expect(failure).toContainText('This token may not search the text of runs');
  await expect(panel.getByText('No run matches.')).toHaveCount(0);
  await expect(panel.getByText('No match in the indexed text.')).toHaveCount(0);
});

for (const { label, width, height } of [
  { label: 'desktop', width: 1440, height: 900 },
  { label: 'phone', width: 390, height: 844 },
]) {
  test(`at ${label} width the results do not scroll the page sideways and axe finds nothing serious`, async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width, height });
    await mockApi(page);
    await mockContentSearch(page, () => ({ body: ANSWER }));
    await gotoDashboard(page, 'tab=runs');
    await page.getByRole('button', { name: 'Search inside runs' }).click();
    const panel = dialog(page);
    await panel.getByLabel('Text', { exact: true }).fill('api key');
    await panel.getByRole('button', { name: 'Search', exact: true }).click();
    await expect(panel.getByRole('link', { name: 'Open run run-001' })).toBeVisible();
    expect((await pageLevelOverflow(page)).offenders).toEqual([]);
    const results = await new AxeBuilder({ page }).analyze();
    const serious = results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
    expect(serious, JSON.stringify(serious.map((v) => [v.id, v.nodes.length]))).toEqual([]);
  });
}
