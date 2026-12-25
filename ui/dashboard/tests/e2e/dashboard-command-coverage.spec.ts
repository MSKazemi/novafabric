/**
 * The Coverage view of the Commands tab: where each `nova` command lives in the
 * dashboard. It is reached with a link, used with the keyboard, readable at a
 * phone width, and a row's link opens the tab without losing Back.
 */
import { test, expect } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { gotoDashboard, mockApi } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';

const TABLE = 'Where each command lives in the dashboard';

test('a link opens the Coverage view with its counts and one row per command', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page, 'tab=commands&cmdview=coverage');
  await expect(page.getByRole('table', { name: TABLE })).toBeVisible();
  const sentence = page.getByText(/^\d+ commands: \d+ on a screen, \d+ as a form, \d+ CLI only\.$/);
  await expect(sentence).toBeVisible();
  const [total, screen, form, cli] = ((await sentence.textContent()) ?? '').match(/\d+/g)!.map(Number);
  expect(screen! + form! + cli!).toBe(total);
  // The header row plus one row per command.
  await expect(page.getByRole('row')).toHaveCount(total! + 1);
});

test('the place filter works with the keyboard and stays in the address', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page, 'tab=commands&cmdview=coverage');
  const all = page.getByRole('radio', { name: /^All/ });
  await all.focus();
  // All, On a screen, Form, CLI only.
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  await expect(page.getByRole('radio', { name: /^CLI only/ })).toHaveAttribute('aria-checked', 'true');
  await expect(page).toHaveURL(/cov=cli/);
  const serve = page.getByRole('row', { name: /nova serve\b/ });
  await expect(serve).toContainText('CLI only');
  await expect(serve).toContainText('Starts the dashboard server process itself.');
  await page.goBack();
  await expect(page).toHaveURL(/cov=form/);
});

test('a row on a screen opens its tab, and Back returns to the same view', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page, 'tab=commands&cmdview=coverage&covq=nova+diff');
  const row = page.getByRole('row', { name: /nova diff\b/ });
  await row.getByRole('link', { name: 'Open Diff' }).click();
  await expect(page).toHaveURL(/\?tab=diff$/);
  await expect(page.getByRole('table', { name: TABLE })).toHaveCount(0);
  await page.goBack();
  await expect(page.getByRole('table', { name: TABLE })).toBeVisible();
  await expect(page.getByRole('searchbox', { name: 'Filter commands' })).toHaveValue('nova diff');
});

test('a form row opens the form of that command', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page, 'tab=commands&cmdview=coverage&covq=label+list');
  await page.getByRole('button', { name: 'Open form for nova label list' }).click();
  await expect(page.getByRole('heading', { name: 'nova label list' })).toBeVisible();
  await expect(page).not.toHaveURL(/cmdview=coverage/);
});

for (const { label, width, height } of [
  { label: 'desktop', width: 1440, height: 900 },
  { label: 'phone', width: 390, height: 844 },
]) {
  test(`at ${label} width the page does not scroll sideways and axe finds nothing serious`, async ({ page }) => {
    // The scan reads every row of the table: the same limit as the other axe spec.
    test.setTimeout(120_000);
    await page.setViewportSize({ width, height });
    await mockApi(page);
    await gotoDashboard(page, 'tab=commands&cmdview=coverage');
    await expect(page.getByRole('table', { name: TABLE })).toBeVisible();
    expect((await pageLevelOverflow(page)).offenders).toEqual([]);
    const results = await new AxeBuilder({ page }).analyze();
    const serious = results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
    expect(serious, JSON.stringify(serious.map((v) => [v.id, v.nodes.length]))).toEqual([]);
  });
}
