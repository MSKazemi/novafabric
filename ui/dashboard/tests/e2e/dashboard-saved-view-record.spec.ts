/**
 * Runs → saved views bar: the record of a saved view, as `nova view show <id>` prints it.
 * Keyboard only, no request when it opens, the reason a view cannot be applied as text,
 * and every control of a view at least 24 x 24 px.
 */
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { gotoDashboard, mockApi } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';

const VIEWS = {
  views_dir: '/srv/nova/views',
  warnings: [],
  truncated: false,
  views: [
    {
      view_id: 'errs', name: 'Errors this week', description: 'Failed runs of the review agent', tags: ['dashboard:runs'],
      query: { select: ['count()'], where: ['status:error'], since: '2026-12-18' },
      created_at: '2026-12-20T09:00:00Z', updated_at: null, view_hash: 'sha256:abc123',
      dashboard: { f: 'status:error', scope: 'node', since: '2026-12-18', until: '', status: 'all', sort: 'newest' },
      dashboard_unavailable_reason: null, cli_equivalent: 'nova view run errs',
    },
    {
      view_id: 'cost-by-model', name: 'cost-by-model', description: null, tags: [],
      query: { select: ['sum(cost)'], group_by: ['model'] },
      created_at: '2026-12-01T08:00:00Z', updated_at: null, view_hash: 'sha256:def456',
      dashboard: null, dashboard_unavailable_reason: 'the query groups by model, which the run list cannot show',
      cli_equivalent: 'nova view run cost-by-model',
    },
  ],
};

async function open(page: Page) {
  await mockApi(page, { '/api/views': { body: VIEWS } });
  await gotoDashboard(page, 'tab=runs');
  await page.getByRole('button', { name: 'More filters' }).click();
  await expect(page.getByRole('button', { name: 'Show view Errors this week' })).toBeVisible();
}

test('keyboard only: a record opens without a request, and a second press closes it', async ({ page }) => {
  await open(page);
  const viewReads: string[] = [];
  page.on('request', (r) => {
    if (new URL(r.url()).pathname.startsWith('/api/views')) viewReads.push(`${r.method()} ${r.url()}`);
  });
  const show = page.getByRole('button', { name: 'Show view cost-by-model' });
  await show.focus();
  await expect(show).toHaveAttribute('aria-expanded', 'false');
  await page.keyboard.press('Enter');
  await expect(show).toHaveAttribute('aria-expanded', 'true');
  const record = page.getByRole('region', { name: 'Saved view cost-by-model' });
  await expect(record).toContainText('Cannot be applied to the run list: the query groups by model, which the run list cannot show');
  await expect(record).toContainText('No description');
  await expect(record).toContainText('Never updated');
  await expect(record.getByTestId('saved-view-command')).toHaveText('nova view show cost-by-model --views-dir /srv/nova/views');
  expect(JSON.parse((await record.getByTestId('saved-view-query').textContent()) ?? '')).toEqual(VIEWS.views[1].query);
  await expect(show).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(record).toHaveCount(0);
  expect(viewReads).toEqual([]);
});

for (const width of [1024, 390] as const) {
  test(`at ${width}px no control of a saved view is under 24 px, the page does not scroll sideways, axe finds nothing serious`, async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width, height: 900 });
    await open(page);
    await page.getByRole('button', { name: 'Show view Errors this week' }).click();
    await expect(page.getByRole('region', { name: 'Saved view Errors this week' })).toBeVisible();
    expect((await pageLevelOverflow(page)).offenders).toEqual([]);
    const sizes = await new AxeBuilder({ page }).include('[data-testid="runs-saved-views"]').withRules(['target-size']).analyze();
    expect(sizes.violations.flatMap((v) => v.nodes.map((n) => n.target.join(' ')))).toEqual([]);
    const results = await new AxeBuilder({ page }).analyze();
    const serious = results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
    expect(serious, JSON.stringify(serious.map((v) => [v.id, v.nodes.length]))).toEqual([]);
  });
}
