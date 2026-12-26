/**
 * The experimental five-area navigation in a real browser: the switch, the 30 view links,
 * focus after navigation, the classic preferences, and both themes at four widths.
 * `dashboard-shell.spec.ts` covers the classic layout, which stays the default.
 */
import { test, expect, type Page, type TestInfo } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { dirname, join } from 'node:path';
import { TAB_REGISTRY } from '../../src/lib/tabRegistry';
import { gotoDashboard, mockApi, nav, tabButton, urlParam } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';
import { VIEW_ROUTES } from './fixtures/views';

const AREAS = ['Overview', 'Investigate', 'Evidence & Trust', 'Operations', 'Advanced Tools'];
const WIDTHS = [390, 768, 1024, 1440] as const;
const THEMES = ['light', 'dark'] as const;

const area = (page: Page, name: string) => nav(page).getByRole('button', { name, exact: true });
const heading = (page: Page) => page.getByRole('heading', { level: 1 });

async function useFiveAreas(page: Page, theme?: 'light' | 'dark') {
  await page.addInitScript((t) => {
    try {
      localStorage.setItem('novafabric.layout', 'areas');
      if (t) localStorage.setItem('novafabric.theme', t);
    } catch { /* a frame without storage */ }
  }, theme);
}

/** Beside the run's JSON report when there is one (the test VM copies that folder back). */
function pictureFile(info: TestInfo, name: string): string {
  const report = process.env.PLAYWRIGHT_JSON_OUTPUT_NAME;
  return report ? join(dirname(report), 'pictures', `${name}.png`) : info.outputPath(`${name}.png`);
}

test('the classic layout is the default, and the switch is kept over a reload', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page);
  await expect(area(page, 'Runs & Debug')).toBeVisible();
  await expect(area(page, 'Evidence & Trust')).toHaveCount(0);

  await page.getByRole('button', { name: 'Appearance' }).click();
  await page.getByRole('button', { name: 'Five areas' }).click();
  for (const name of AREAS) await expect(area(page, name)).toBeVisible();
  await expect(area(page, 'Runs & Debug')).toHaveCount(0);

  await page.reload();
  for (const name of AREAS) await expect(area(page, name)).toBeVisible();

  await page.getByRole('button', { name: 'Appearance' }).click();
  await page.getByRole('button', { name: 'Classic' }).click();
  await expect(area(page, 'Runs & Debug')).toBeVisible();
});

test('every view link opens its view in its area', async ({ page }) => {
  test.setTimeout(180_000);
  expect(TAB_REGISTRY).toHaveLength(30);
  await useFiveAreas(page);
  await mockApi(page);
  for (const { id, label, destination } of TAB_REGISTRY) {
    await gotoDashboard(page, `tab=${id}`);
    await expect(area(page, destination), id).toHaveAttribute('aria-expanded', 'true');
    await expect(tabButton(page, label), id).toHaveAttribute('aria-current', 'page');
    await expect(heading(page), id).toHaveText(label);
  }
});

test('focus lands on the view heading after navigation, not on the first load', async ({ page }) => {
  await useFiveAreas(page);
  await mockApi(page);
  await gotoDashboard(page);
  await expect(heading(page)).not.toBeFocused();

  // Sidebar.
  await area(page, 'Investigate').click();
  await tabButton(page, 'Diff').click();
  await expect(heading(page)).toHaveText('Diff');
  await expect(heading(page)).toBeFocused();

  // g shortcut; the announcement names the view.
  await page.keyboard.press('g');
  await page.keyboard.press('s');
  await expect(heading(page)).toHaveText('Seal');
  await expect(heading(page)).toBeFocused();
  await expect(page.getByText('Seal view', { exact: true })).toBeAttached();

  // Command palette, which gives the focus back to its opener before the view takes it.
  await page.keyboard.press('Control+k');
  const palette = page.getByRole('dialog', { name: 'Command palette' });
  await palette.getByRole('combobox').fill('Storage');
  await page.keyboard.press('Enter');
  await expect(heading(page)).toHaveText('Storage');
  await expect(heading(page)).toBeFocused();

  // The link from the promotion task.
  await area(page, 'Evidence & Trust').click();
  await nav(page).getByRole('button', { name: 'Promote in Registry' }).click();
  await expect.poll(() => urlParam(page, 'tab')).toBe('registry');
  await expect(heading(page)).toBeFocused();
});

test('Back to Home still returns the focus to the button that opened the run', async ({ page }) => {
  await useFiveAreas(page);
  await mockApi(page);
  await gotoDashboard(page);
  const open = page.getByRole('button', { name: /^Open run run-002,/ });

  await open.focus();
  await page.keyboard.press('Enter');
  await expect.poll(() => urlParam(page, 'run')).toBe('run-002');
  await expect(heading(page)).toHaveText('Runs');
  await expect(heading(page)).toBeFocused();

  await page.goBack();
  await expect(heading(page)).toHaveText('Home');
  await expect(open).toBeFocused();
});

test('the classic layout leaves the focus where it was', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page);
  await page.keyboard.press('g');
  await page.keyboard.press('s');
  await expect(heading(page)).toHaveText('Seal');
  await expect(heading(page)).not.toBeFocused();
});

test('using the five areas writes no classic preference', async ({ page }) => {
  const classic = {
    'novafabric.sidebar-groups': '["Compliance","Platform"]',
    'novafabric.sidebar-collapsed': 'false',
    'novafabric.theme': 'dark',
    'novafabric.accent': 'green',
    'novafabric.density': 'compact',
  };
  await page.addInitScript((values) => {
    try {
      if (sessionStorage.getItem('seeded-classic')) return;
      sessionStorage.setItem('seeded-classic', '1');
      for (const [k, v] of Object.entries(values)) localStorage.setItem(k, v);
    } catch { /* a frame without storage */ }
  }, classic);
  await mockApi(page);
  await gotoDashboard(page);

  await page.getByRole('button', { name: 'Appearance' }).click();
  await page.getByRole('button', { name: 'Five areas' }).click();
  await page.keyboard.press('Escape');
  await area(page, 'Operations').click();
  await tabButton(page, 'Storage').click();
  await page.keyboard.press('g');
  await page.keyboard.press('s');
  await page.getByRole('button', { name: 'Collapse sidebar' }).click();
  await page.reload();
  // The width chosen here holds, under the new layout's own key.
  await expect(page.getByRole('button', { name: 'Expand sidebar' })).toBeVisible();

  const stored = await page.evaluate(
    (keys) => Object.fromEntries(keys.map((k) => [k, localStorage.getItem(k)])),
    Object.keys(classic),
  );
  expect(stored).toEqual(classic);
});

test('each layout takes its own sidebar width at the switch, without a reload', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page);
  const choose = async (name: 'Classic' | 'Five areas') => {
    await page.getByRole('button', { name: 'Appearance' }).click();
    await page.getByRole('button', { name, exact: true }).click();
    await page.keyboard.press('Escape');
  };
  const rail = page.getByRole('button', { name: 'Expand sidebar' });
  const wide = page.getByRole('button', { name: 'Collapse sidebar' });

  await choose('Five areas');
  await wide.click();
  await expect(rail).toBeVisible();

  await choose('Classic');
  await expect(wide).toBeVisible();

  await choose('Five areas');
  await expect(rail).toBeVisible();
});

test('a short window keeps the whole Appearance panel in reach', async ({ page }) => {
  await page.setViewportSize({ width: 844, height: 390 });
  await mockApi(page);
  await gotoDashboard(page);
  await page.getByRole('button', { name: 'Appearance' }).click();

  const panel = page.getByRole('dialog', { name: 'Appearance settings' });
  // The whole panel, its top edge and first label included, not only the first buttons.
  await expect(panel).toBeInViewport({ ratio: 1 });
  await expect(panel.getByRole('button', { name: 'Light' })).toBeInViewport({ ratio: 1 });
  const keys = panel.getByRole('checkbox');
  await keys.scrollIntoViewIfNeeded();
  await expect(keys).toBeInViewport({ ratio: 1 });
});

test('the icon rail reaches the views of each area', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await useFiveAreas(page);
  await mockApi(page);
  await gotoDashboard(page);
  for (const name of AREAS) await expect(area(page, name)).toBeVisible();
  await area(page, 'Operations').click();
  await nav(page).getByTitle('Storage (g b)').click();
  await expect(heading(page)).toHaveText('Storage');
  await expect(heading(page)).toBeFocused();
});

for (const width of WIDTHS) {
  for (const theme of THEMES) {
    test(`five areas at ${width}px, ${theme}: no serious violation and no sideways scroll`, async ({ page }, info) => {
      test.setTimeout(90_000);
      await page.setViewportSize({ width, height: 900 });
      await page.emulateMedia({ colorScheme: theme });
      await useFiveAreas(page, theme);
      await mockApi(page, VIEW_ROUTES);

      // The area with the link's target, a long list of rows, and last (it is the one in the
      // pictures, and its data is mocked) a view of the split area.
      for (const [tab, label] of [['registry', 'Registry'], ['storage', 'Storage'], ['audit', 'Audit']] as const) {
        await gotoDashboard(page, `tab=${tab}`);
        await expect(heading(page)).toHaveText(label);
        await expect(page.getByText(`${label} view`, { exact: true })).toBeAttached();
        await page.waitForLoadState('networkidle');
        const { violations } = await new AxeBuilder({ page }).analyze();
        expect(
          violations.filter((v) => v.impact === 'serious' || v.impact === 'critical' || ['heading-order', 'region'].includes(v.id))
            .map((v) => ({ id: v.id, targets: v.nodes.slice(0, 4).map((n) => n.target.join(' ')) })),
          `${tab} at ${width}px ${theme}`,
        ).toEqual([]);
        const { offenders } = await pageLevelOverflow(page);
        expect(offenders, `${tab} at ${width}px ${theme}`).toEqual([]);
      }

      await expect(page.getByRole('row', { name: /serve\.start/ })).toBeVisible();
      await page.screenshot({ path: pictureFile(info, `areas-audit-${width}-${theme}`), animations: 'disabled' });
      if (width === 1440) {
        await page.getByRole('button', { name: 'Appearance' }).click();
        await page.screenshot({ path: pictureFile(info, `areas-switch-${width}-${theme}`), animations: 'disabled' });
      }
    });
  }
}
