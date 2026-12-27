/**
 * Starting views in a real browser: the first screen of a bare address, the order of the
 * sidebar, and that `g` shortcuts and the command palette still reach all 30 views.
 * That a view grants nothing is in `tenant-isolation.spec.ts`.
 */
import { test, expect, type Page, type TestInfo } from '@playwright/test';
import { dirname, join } from 'node:path';
import { gotoDashboard, mockApi, nav, tabButton, urlParam } from './fixtures/dashboard';
import { LINKS } from './fixtures/links';

const KEY = 'novafabric.starting-view';
const VIEWS = [
  { id: 'developer', home: 'runs', heading: 'Runs', firstSection: 'Runs & Debug' },
  { id: 'evidence', home: 'evidence', heading: 'Evidence', firstSection: 'Provenance & Trust' },
  { id: 'operations', home: 'ops', heading: 'Ops', firstSection: 'Platform' },
] as const;

const heading = (page: Page) => page.getByRole('heading', { level: 1 });
const firstSection = (page: Page) => nav(page).getByRole('button').first();

/** The stored choice, set once per tab, so that what the test then does with it is kept. */
async function choose(page: Page, view: string) {
  await page.addInitScript(([key, value]) => {
    try {
      if (sessionStorage.getItem('e2e-starting-view')) return;
      sessionStorage.setItem('e2e-starting-view', '1');
      localStorage.setItem(key, value);
    } catch { /* a frame without storage */ }
  }, [KEY, view]);
}

/** Beside the run's JSON report when there is one (the test VM copies that folder back). */
function pictureFile(info: TestInfo, name: string): string {
  const report = process.env.PLAYWRIGHT_JSON_OUTPUT_NAME;
  return report ? join(dirname(report), 'pictures', `${name}.png`) : info.outputPath(`${name}.png`);
}

test('with no choice, a bare address opens Home and stays bare', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page);
  await expect(heading(page)).toHaveText('Home');
  expect(urlParam(page, 'tab')).toBeNull();
  await expect(firstSection(page)).toContainText('Overview');
});

for (const view of VIEWS) {
  test(`${view.id}: opens on its screen, and Home and view links still open what they name`, async ({ page }) => {
    await choose(page, view.id);
    await mockApi(page);
    await gotoDashboard(page);
    await expect(heading(page)).toHaveText(view.heading);
    expect(urlParam(page, 'tab')).toBe(view.home);
    await expect(firstSection(page)).toContainText(view.firstSection);

    // Home is now named in the address, so a reload does not move off it.
    await page.keyboard.press('g');
    await page.keyboard.press('h');
    await expect(heading(page)).toHaveText('Home');
    expect(urlParam(page, 'tab')).toBe('home');
    await page.reload();
    await expect(heading(page)).toHaveText('Home');

    await gotoDashboard(page, 'tab=policy');
    await expect(heading(page)).toHaveText('Policy');
  });

  test(`${view.id}: g shortcuts and the command palette reach all 30 views`, async ({ page }) => {
    test.setTimeout(180_000);
    await choose(page, view.id);
    await mockApi(page);
    await gotoDashboard(page);
    expect(LINKS).toHaveLength(30);
    for (const [id, label, key] of LINKS) {
      await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
      await page.keyboard.press('g');
      await page.keyboard.press(key);
      await expect(heading(page), id).toHaveText(label);
      await expect(tabButton(page, label), id).toHaveAttribute('aria-current', 'page');
    }

    await page.keyboard.press('Control+k');
    const palette = page.getByRole('dialog', { name: 'Command palette' });
    for (const [id, label] of LINKS) {
      await palette.getByRole('combobox', { name: 'Search commands' }).fill(label);
      await expect(palette.getByRole('option', { name: new RegExp(`^${label}\\b`) }).first(), id).toBeVisible();
    }
  });
}

// A starting view applies to a bare address. A link that names a run is not one.
// `kept`: the console drops a lone `run_a` or `run_b` outside Diff, with or without a view.
for (const { param, kept } of [
  { param: 'run', kept: 'run-001' },
  { param: 'run_a', kept: null },
  { param: 'run_b', kept: null },
]) {
  test(`a link with ?${param}= and no tab opens Home, as with no starting view`, async ({ page }) => {
    await choose(page, 'operations');
    await mockApi(page);
    await gotoDashboard(page, `${param}=run-001`);
    await expect(heading(page)).toHaveText('Home');
    expect(urlParam(page, 'tab')).toBeNull();
    await expect.poll(() => urlParam(page, param)).toBe(kept);
  });
}

test('choosing a view reorders the sidebar at once, keeps the current screen and stores one word', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page, 'tab=policy');
  const before = await page.evaluate(() => Object.keys(localStorage).sort());

  await page.getByRole('button', { name: 'Appearance' }).click();
  const choice = page.getByRole('group', { name: 'Starting view' });
  await choice.getByRole('button', { name: 'Operations' }).click();
  await expect(firstSection(page)).toContainText('Platform');
  await expect(heading(page)).toHaveText('Policy');
  expect(await page.evaluate((k) => localStorage.getItem(k), KEY)).toBe('operations');
  expect(await page.evaluate(() => Object.keys(localStorage).sort())).toEqual([...before, KEY].sort());

  await choice.getByRole('button', { name: 'Default' }).click();
  await expect(firstSection(page)).toContainText('Overview');
  expect(await page.evaluate(() => Object.keys(localStorage).sort())).toEqual(before);
});

test('pictures of the choice at two widths in both themes', async ({ page }, info) => {
  await mockApi(page);
  await choose(page, 'evidence');
  await gotoDashboard(page);
  for (const theme of ['light', 'dark'] as const) {
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme);
      await page.getByRole('button', { name: 'Appearance' }).click();
      await expect(page.getByRole('group', { name: 'Starting view' })).toBeInViewport();
      await page.screenshot({ path: pictureFile(info, `starting-view-${width}-${theme}`) });
      await page.keyboard.press('Escape');
    }
  }
});
