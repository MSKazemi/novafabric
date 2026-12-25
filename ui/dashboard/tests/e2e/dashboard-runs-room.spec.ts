/**
 * Runs → how much room the list has, and where the controls above it went: the run aggregates and
 * "Failed runs first" are beside the list while no run is open (from 1024 px) and behind a button
 * in the list column otherwise; the date range and the saved views are behind "More filters".
 */
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { gotoDashboard, urlParam } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';
import { mockRunsList, visibleRunRows } from './fixtures/runs-list';

const OVERVIEW = 'Failed runs and aggregates';

async function open(page: Page, width: number, height: number, { morePages = false } = {}) {
  await page.setViewportSize({ width, height });
  await mockRunsList(page, { morePages });
  await gotoDashboard(page, 'tab=runs');
  await expect(page.locator('[data-run-row]').first()).toBeAttached();
  await page.waitForLoadState('networkidle');
}

const list = (page: Page) => page.locator('[data-runs-list]');
const detail = (page: Page) => page.getByRole('region', { name: 'Run detail' });
const failed = (page: Page) => page.getByRole('region', { name: 'Failed runs first' });
const moreFilters = (page: Page) => page.getByRole('button', { name: 'More filters' });

async function seriousViolations(page: Page) {
  const results = await new AxeBuilder({ page }).analyze();
  return results.violations
    .filter((v) => v.impact === 'serious' || v.impact === 'critical')
    .map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`);
}

for (const [width, height] of [[1440, 768], [1280, 720]] as const) {
  for (const morePages of [false, true]) {
    const list = morePages ? 'a list with a next page' : 'a whole list';
    test(`at ${width}x${height} at least five runs of ${list} are visible without scrolling`, async ({ page }) => {
      await open(page, width, height, { morePages });
      // The panel is there, with its runs: the room is not won by leaving it out.
      await expect(failed(page).getByRole('button')).toHaveCount(5);
      await expect(failed(page).getByRole('button').first()).toBeInViewport();
      if (morePages) await expect(page.getByRole('button', { name: 'Load more' })).toBeAttached();
      const rows = await visibleRunRows(page);
      console.log(`${width}x${height}, ${list}: ${rows.count} rows visible, first at y=${rows.firstTop}`);
      expect(rows.count).toBeGreaterThanOrEqual(5);
    });
  }
}

test('beside the list while no run is open; in the column, closed, with a run open; read once', async ({ page }) => {
  const reads: string[] = [];
  page.on('request', (r) => {
    const url = new URL(r.url());
    if (url.pathname === '/api/analytics/summary') reads.push('summary');
    if (url.pathname === '/api/runs/search' && url.searchParams.get('status')) reads.push('failed');
  });
  await open(page, 1280, 720);
  await expect(detail(page).getByTestId('aggregate-strip')).toBeVisible();
  await expect(detail(page).getByRole('region', { name: 'Failed runs first' })).toBeVisible();
  await expect(list(page).getByRole('button', { name: OVERVIEW })).toHaveCount(0);
  await page.getByRole('button', { name: 'failed', exact: true }).click();
  const before = reads.length;

  // Opening a run from the panel with the keyboard: focus goes into the run it opened.
  await failed(page).getByRole('button').first().focus();
  await page.keyboard.press('Enter');
  await expect.poll(() => urlParam(page, 'run')).not.toBeNull();
  await expect(detail(page)).toBeFocused();
  await expect(detail(page).getByTestId('aggregate-strip')).toHaveCount(0);

  const toggle = list(page).getByRole('button', { name: OVERVIEW });
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await expect(failed(page)).toBeHidden();
  await toggle.focus();
  await page.keyboard.press('Enter');
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  await expect(list(page).getByRole('region', { name: 'Failed runs first' })).toBeVisible();
  // The same panel, moved: the chosen measure is kept and nothing is read again.
  await expect(page.getByRole('button', { name: 'failed', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByTestId('aggregate-strip')).toHaveCount(1);

  await page.locator('body').press('Escape');
  await expect(detail(page).getByTestId('aggregate-strip')).toBeVisible();
  expect(reads.length).toBe(before);
});

test('more filters: closed until wanted, open for a date in the address, and the choice is kept', async ({ page }) => {
  await open(page, 1440, 768);
  const toggle = moreFilters(page);
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await expect(page.getByLabel('From', { exact: true })).toBeHidden();
  await expect(page.getByLabel('Saved view name')).toBeHidden();

  await toggle.focus();
  await page.keyboard.press('Enter');
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  await page.keyboard.press('Tab');
  await expect(page.getByLabel('From', { exact: true })).toBeFocused();
  await expect(page.getByRole('button', { name: 'weekly', exact: true })).toBeVisible();

  await page.reload();
  await expect(moreFilters(page)).toHaveAttribute('aria-expanded', 'true');
  await moreFilters(page).click();
  await page.reload();
  await expect(moreFilters(page)).toHaveAttribute('aria-expanded', 'false');

  // A date that is on opens it; closed again, the date stays in words and can be cleared.
  await page.goto('/dashboard?tab=runs&since=2026-07-01');
  await expect(moreFilters(page)).toHaveAttribute('aria-expanded', 'true');
  await expect(page.getByLabel('From', { exact: true })).toHaveValue('2026-07-01');
  await moreFilters(page).click();
  await expect(page.getByTestId('runs-dates-on')).toHaveText(/Dates: from 2026-07-01/);
  const clear = page.getByRole('button', { name: 'Clear dates' });
  await clear.focus();
  await page.keyboard.press('Enter');
  await expect.poll(() => urlParam(page, 'since')).toBeNull();
  await expect(page.getByTestId('runs-dates-on')).toHaveCount(0);
  await expect(moreFilters(page)).toBeFocused();
});

for (const scheme of ['light', 'dark'] as const) {
  for (const [width, height] of [[1440, 900], [390, 844]] as const) {
    test(`at ${width}px, ${scheme}: no sideways scroll and no serious axe finding, closed and open`, async ({ page }) => {
      test.setTimeout(120_000);
      await page.emulateMedia({ colorScheme: scheme });
      await open(page, width, height);
      const check = async (state: string) => {
        expect((await pageLevelOverflow(page)).offenders, state).toEqual([]);
        expect(await seriousViolations(page), state).toEqual([]);
      };
      await check('closed');
      await moreFilters(page).click();
      if (width < 1024) {
        const toggle = page.getByRole('button', { name: OVERVIEW });
        await expect(toggle).toHaveAttribute('aria-expanded', 'false');
        await expect(failed(page)).toBeHidden();
        await toggle.click();
      }
      await expect(failed(page)).toBeVisible();
      await check('open');
    });
  }
}
