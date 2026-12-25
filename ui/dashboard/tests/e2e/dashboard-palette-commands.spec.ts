/**
 * The command palette finds every `nova` command and says where it lives. In a real browser,
 * with the keyboard only: a command with a screen opens the screen, any other opens the form
 * that writes the line to copy. The list of commands is loaded when the palette opens.
 *
 * With SHOTS=<folder> the pictures of the palette are written there.
 */
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { mockApi, gotoDashboard, tabButton, urlParam } from './fixtures/dashboard';

const palette = (page: Page) => page.getByRole('dialog', { name: 'Command palette' });
const field = (page: Page) => palette(page).getByRole('combobox', { name: 'Search commands' });
const active = (page: Page) => palette(page).getByRole('option', { selected: true });

async function type(page: Page, query: string) {
  await page.keyboard.press('Control+k');
  await expect(field(page)).toBeFocused();
  await page.keyboard.type(query);
}

test('a command with a screen: Enter opens the screen', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page);
  await type(page, 'nova diff');
  await expect(active(page)).toHaveAccessibleName(/^nova diff On a screen: Diff /);
  await page.keyboard.press('Enter');
  await expect(palette(page)).toBeHidden();
  await expect(tabButton(page, 'Diff')).toHaveAttribute('aria-current', 'page');
});

test('a command with a form: Enter opens that form, and the link keeps it', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page);
  await type(page, 'nova a2a-card verify');
  await expect(active(page)).toHaveAccessibleName(/^nova a2a-card verify Form: copy the command /);
  await page.keyboard.press('Enter');
  const heading = page.getByRole('heading', { level: 2, name: 'nova a2a-card verify' });
  await expect(heading).toBeVisible();
  await expect(page.getByText('Commands view, form for nova a2a-card verify')).toBeAttached();
  await page.reload();
  await expect(heading).toBeVisible();

  // Again from inside the tab, and from its Coverage view.
  await page.getByRole('tab', { name: 'Coverage' }).click();
  await type(page, 'nova login');
  await expect(active(page)).toHaveAccessibleName(/^nova login CLI only /);
  await page.keyboard.press('Enter');
  await expect(page.getByRole('heading', { level: 2, name: 'nova login' })).toBeVisible();
  await expect.poll(() => urlParam(page, 'cmdview')).toBeNull();

  // Another view does not carry the form along, nor does the announcement on return.
  await page.keyboard.press('g');
  await page.keyboard.press('h');
  await expect.poll(() => urlParam(page, 'cmd')).toBeNull();
  await page.keyboard.press('g');
  await page.keyboard.press('1');
  await expect(page.getByText('Commands view', { exact: true })).toBeAttached();
});

test('a CLI-only command says why, and its form has the line to copy', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page);
  await type(page, 'credentials keyring');
  await expect(active(page)).toContainText('CLI only');
  await expect(active(page)).toContainText('Stores credentials in the local keyring/config on the developer machine.');
  await page.keyboard.press('Enter');
  await expect(page.getByTestId('command-preview')).toHaveText(/^nova login/);
  await expect(page.getByRole('button', { name: 'Copy command to clipboard' })).toBeVisible();
});

test('the list of commands is loaded with the palette, not with the page', async ({ page }) => {
  const chunks: string[] = [];
  page.on('request', (r) => {
    if (/\/_astro\/(paletteIndex|commandRegistry|coverage)\b/.test(r.url())) chunks.push(r.url());
  });
  await mockApi(page);
  await gotoDashboard(page);
  await expect(page.getByRole('heading', { name: 'System Health' })).toBeVisible();
  expect(chunks).toEqual([]);
  await type(page, 'nova seal init');
  await expect(active(page)).toHaveAccessibleName(/^nova seal init CLI only /);
  expect(chunks.some((url) => url.includes('paletteIndex'))).toBe(true);
});

test('without the list the palette still opens views, and says what is missing', async ({ page }) => {
  await mockApi(page);
  await page.route(/\/_astro\/paletteIndex\b/, (route) => route.abort());
  await gotoDashboard(page);
  await type(page, 'lineage');
  await expect(palette(page).getByRole('status')).toContainText('The list of nova commands could not be loaded.');
  await page.keyboard.press('Enter');
  await expect(tabButton(page, 'Lineage')).toHaveAttribute('aria-current', 'page');
});

for (const theme of ['light', 'dark'] as const) {
  for (const [width, height] of [[1440, 900], [390, 844]] as const) {
    test(`a11y: ${width}px ${theme} theme, no axe finding, nothing cut off`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.emulateMedia({ colorScheme: theme });
      await page.addInitScript((t) => {
        try { localStorage.setItem('novafabric.theme', t); } catch { /* storage unavailable */ }
      }, theme);
      await mockApi(page);
      await gotoDashboard(page);
      await type(page, 'nova seal');
      await expect(active(page)).toHaveAccessibleName(/^nova seal /);
      await expect(palette(page).getByText(/^20 of \d+ commands shown\./).last()).toBeVisible();
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
      const found = await new AxeBuilder({ page }).include('[role="dialog"]').analyze();
      expect(found.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(' | ')}`)).toEqual([]);
      const list = palette(page).getByRole('listbox');
      expect(await list.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
      if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/palette-${theme}-${width}.png` });
    });
  }
}
