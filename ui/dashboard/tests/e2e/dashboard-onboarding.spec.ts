/**
 * #265 — first-run onboarding on Home while the store has no runs.
 *
 * Copy-only: the panel builds a `nova capture` command, never executes it and never
 * writes to the server. It appears only when /api/stats reports exactly zero runs — a
 * refused (null) count or real runs must not show it. Served from fixtures, no server.
 *
 * Also: at 1440px and 390px the guide and the labelled sample mode do not scroll sideways,
 * are reachable with the keyboard and have no serious axe findings; the sample mode never
 * uses an evidence word (verified, valid, signed…); and a token typed into the connect form
 * appears only under its own localStorage key, never in the URL, the copied command or the page.
 */
import { test, expect, type Locator, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { STATS, RUNS_LIST, mockApi, gotoDashboard } from './fixtures/dashboard';

const EMPTY = {
  '/api/stats': { body: { ...STATS, run_count: 0, failed_run_count: 0, passed_run_count: 0 } },
  '/api/runs': { body: { ...RUNS_LIST, runs: [], count: 0, total: 0 } },
};

/** Words that would present a synthetic sample as captured or checked evidence. */
const EVIDENCE_CLAIM = /\b(verified|valid|validated|signed|sealed|trusted|authentic|genuine|real capture)\b/i;

function panel(page: Page) {
  return page.getByRole('region', { name: 'Capture your first run' });
}

function sampleMode(page: Page) {
  return page.getByTestId('sample-mode');
}

/** Press Tab (or Shift+Tab) until `target` has focus; fail after `max` stops. */
async function tabUntil(page: Page, target: Locator, step: string, { back = false, max = 60 } = {}) {
  for (let i = 0; i < max; i += 1) {
    await page.keyboard.press(back ? 'Shift+Tab' : 'Tab');
    if (await target.evaluate((el) => el === document.activeElement)) return;
  }
  throw new Error(`${step}: not reached with ${back ? 'Shift+Tab' : 'Tab'} in ${max} stops`);
}

/** Neither `region`, the scrolling main area nor the page scrolls sideways at this width. */
async function expectNoHorizontalScroll(page: Page, region: Locator, where: string) {
  const width = page.viewportSize()!.width;
  const box = await region.boundingBox();
  expect(box, `${where}: not laid out`).not.toBeNull();
  expect(box!.x + box!.width, `${where}: right edge past the ${width}px viewport`).toBeLessThanOrEqual(width + 1);
  expect(await region.evaluate((el) => el.scrollWidth - el.clientWidth), `${where}: content wider than its box`)
    .toBeLessThanOrEqual(1);
  expect(
    await page.locator('#main-content').evaluate((el) => el.scrollWidth - el.clientWidth),
    `${where}: the main area scrolls sideways`,
  ).toBeLessThanOrEqual(1);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth),
    `${where}: the page scrolls sideways`,
  ).toBeLessThanOrEqual(1);
}

async function seriousViolations(page: Page, selector: string) {
  const results = await new AxeBuilder({ page }).include(selector).analyze();
  return results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
}

test.describe('first-run onboarding (#265)', () => {
  test('shows the guide and a copy-only command when there are no runs', async ({ page }) => {
    await mockApi(page, EMPTY);
    await gotoDashboard(page);

    await expect(panel(page)).toBeVisible();
    await expect(page.getByTestId('onboarding-command')).toHaveText(
      `nova capture --output-dir ${RUNS_LIST.capsule_dir} -- python agent.py`,
    );
    await expect(panel(page).getByText(/does not run this command and sends nothing to the server/)).toBeVisible();
  });

  test('is operable from the keyboard and never sends a write request', async ({ page }) => {
    const writes: string[] = [];
    page.on('request', (r) => {
      if (new URL(r.url()).pathname.startsWith('/api/') && r.method() !== 'GET') writes.push(`${r.method()} ${r.url()}`);
    });
    await mockApi(page, EMPTY);
    await gotoDashboard(page);
    await expect(panel(page)).toBeVisible();

    const input = panel(page).getByLabel('Command to capture');
    await input.focus();
    await input.fill('python -m my_agent --task demo');
    await panel(page).getByRole('radio', { name: 'standard (default)' }).focus();
    await page.keyboard.press('ArrowRight');
    await expect(panel(page).getByRole('radio', { name: 'forensic' })).toBeChecked();
    await expect(page.getByTestId('onboarding-command')).toHaveText(
      `NOVA_CAPTURE_LEVEL=forensic nova capture --output-dir ${RUNS_LIST.capsule_dir} -- python -m my_agent --task demo`,
    );

    const copy = panel(page).getByRole('button', { name: 'Copy capture command' });
    await copy.focus();
    await page.keyboard.press('Enter');
    // Headless clipboards vary; either outcome is announced, and nothing runs.
    await expect(panel(page).getByRole('status').first()).toHaveText(/Command copied|Clipboard unavailable/);

    await panel(page).getByRole('button', { name: 'Check for runs' }).click();
    await expect(panel(page).getByText(`No runs yet in ${RUNS_LIST.capsule_dir}.`)).toBeVisible();
    expect(writes).toEqual([]);
  });

  test('refuses shell syntax instead of rewriting it', async ({ page }) => {
    await mockApi(page, EMPTY);
    await gotoDashboard(page);
    await expect(panel(page)).toBeVisible();
    await expect(page.getByTestId('onboarding-command')).toBeVisible();

    await panel(page).getByLabel('Command to capture').fill('python a.py | tee log');
    await expect(page.getByTestId('onboarding-command')).toHaveCount(0);
    await expect(panel(page).getByText(/shell syntax/)).toBeVisible();
    await expect(panel(page).getByRole('button', { name: 'Copy capture command' })).toBeDisabled();
  });

  test('is not shown when runs exist', async ({ page }) => {
    await mockApi(page);
    await gotoDashboard(page);
    await expect(page.getByText('Recent Activity')).toBeVisible();
    await expect(panel(page)).toHaveCount(0);
  });

  test('is not shown when the run count is refused (unknown is not zero)', async ({ page }) => {
    await mockApi(page, {
      ...EMPTY,
      '/api/stats': { body: { ...STATS, run_count: null, failed_run_count: null, passed_run_count: null } },
    });
    await gotoDashboard(page);
    await expect(page.getByText('Recent Activity')).toBeVisible();
    await expect(panel(page)).toHaveCount(0);
  });

  test('fits a 390px viewport', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await mockApi(page, EMPTY);
    await gotoDashboard(page);
    await expect(page.getByTestId('onboarding-command')).toBeVisible();
    const box = await page.getByTestId('onboarding-command').boundingBox();
    expect(box).not.toBeNull();
    expect(box!.x + box!.width).toBeLessThanOrEqual(391);
  });

  test('has no serious or critical axe violations', async ({ page }) => {
    await mockApi(page, EMPTY);
    await gotoDashboard(page);
    await expect(panel(page)).toBeVisible();
    const serious = await seriousViolations(page, '[data-testid="onboarding-panel"]');
    expect(serious, JSON.stringify(serious, null, 2)).toEqual([]);
  });

  // The issue's acceptance asks for keyboard use at 390px and 1440px. One test per width
  // walks the guide and the sample mode with Tab, Shift+Tab and Enter only.
  for (const { width, height } of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    test(`at ${width}px: no sideways scroll, keyboard reachable and axe clean, guide and sample mode`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await mockApi(page, EMPTY);
      await gotoDashboard(page);
      await expect(page.getByTestId('onboarding-command')).toBeVisible();
      await expectNoHorizontalScroll(page, panel(page), `guide at ${width}px`);

      // Skip link first, then into main and through the guide's controls in order.
      await page.keyboard.press('Tab');
      await expect(page.getByRole('link', { name: 'Skip to main content', exact: true })).toBeFocused();
      await page.keyboard.press('Enter');
      const explore = panel(page).getByRole('button', { name: 'Explore sample data', exact: true });
      await tabUntil(page, explore, 'Explore sample data');
      await tabUntil(page, panel(page).getByLabel('Command to capture', { exact: true }), 'Command to capture');
      await tabUntil(page, panel(page).getByRole('button', { name: 'Copy capture command', exact: true }), 'Copy capture command');
      await tabUntil(page, panel(page).getByRole('button', { name: 'Check for runs', exact: true }), 'Check for runs');

      let serious = await seriousViolations(page, '[data-testid="onboarding-panel"]');
      expect(serious, JSON.stringify(serious, null, 2)).toEqual([]);

      // Back to "Explore sample data" and into the labelled sample mode.
      await tabUntil(page, explore, 'back to Explore sample data', { back: true });
      await page.keyboard.press('Enter');
      const mode = sampleMode(page);
      await expect(mode).toBeVisible();
      await expect(mode.getByRole('heading', { level: 2, name: 'Sample mode: synthetic data, not your runs', exact: true }))
        .toBeFocused();
      await page.keyboard.press('Tab');
      const leave = mode.getByRole('button', { name: 'Leave sample mode', exact: true });
      await expect(leave).toBeFocused();
      const second = mode.getByRole('button', { name: /sample-run-2/ });
      await tabUntil(page, second, 'sample-run-2');
      await page.keyboard.press('Enter');
      await expect(second).toHaveAttribute('aria-pressed', 'true');
      await expect(mode.getByTestId('sample-run-detail').getByRole('heading', { level: 3 })).toContainText('sample-run-2');

      await expectNoHorizontalScroll(page, mode, `sample mode at ${width}px`);
      await expect(mode).not.toContainText(EVIDENCE_CLAIM);
      serious = await seriousViolations(page, '[data-testid="sample-mode"]');
      expect(serious, JSON.stringify(serious, null, 2)).toEqual([]);

      // Leaving returns focus to the control that entered the mode.
      await tabUntil(page, leave, 'back to Leave sample mode', { back: true });
      await page.keyboard.press('Enter');
      await expect(mode).toHaveCount(0);
      await expect(explore).toBeFocused();
    });
  }

  test('a token typed into the connect form stays out of the URL, the copied command, the page and other storage', async ({ page }) => {
    const SECRET = 'e2e-onboarding-secret-7f3c9a';
    // Record what the dashboard hands to the clipboard; headless clipboards otherwise vary.
    await page.addInitScript(() => {
      const copied: string[] = [];
      (window as unknown as { __copied: string[] }).__copied = copied;
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: { writeText: async (text: string) => { copied.push(text); } },
      });
    });
    await mockApi(page, EMPTY);

    // The real connect flow: no ?token= in the address, the token typed into its field.
    await page.goto('/dashboard');
    await expect(page.getByRole('heading', { level: 1, name: /Connect to\s+nova serve/ })).toBeVisible();
    await page.getByRole('textbox', { name: 'Server URL', exact: true }).fill(new URL(page.url()).origin);
    // The label also holds the token-file hint, so its name is longer than "Session token".
    await page.getByLabel('Session token').fill(SECRET);
    await page.getByRole('button', { name: 'Connect →', exact: true }).click();
    await expect(panel(page)).toBeVisible();
    expect(page.url()).not.toContain(SECRET);

    // Build and copy a command; the copied text and the shown command carry no token.
    const expected = `nova capture --output-dir ${RUNS_LIST.capsule_dir} -- python -m my_agent`;
    await panel(page).getByLabel('Command to capture', { exact: true }).fill('python -m my_agent');
    // Wait for the capsule directory to arrive, so the copied command is the final one.
    await expect(page.getByTestId('onboarding-command')).toHaveText(expected);
    await panel(page).getByRole('button', { name: 'Copy capture command', exact: true }).click();
    await expect(panel(page).getByRole('status').first()).toHaveText(/^Command copied/);
    const copied = await page.evaluate(() => (window as unknown as { __copied: string[] }).__copied);
    expect(copied).toEqual([expected]);
    for (const text of copied) expect(text).not.toContain(SECRET);
    await expect(page.getByTestId('onboarding-command')).not.toContainText(SECRET);

    // Through sample mode and back: still nowhere in the URL or on the page.
    await panel(page).getByRole('button', { name: 'Explore sample data', exact: true }).click();
    await expect(sampleMode(page)).toBeVisible();
    expect(page.url()).not.toContain(SECRET);
    expect(await page.locator('body').innerText()).not.toContain(SECRET);
    await sampleMode(page).getByRole('button', { name: 'Leave sample mode', exact: true }).click();
    await expect(panel(page)).toBeVisible();
    expect(page.url()).not.toContain(SECRET);
    expect(await page.locator('body').innerText()).not.toContain(SECRET);

    // The pasted token is in no store: it has no cookie session here, so memory holds it.
    const holders = await page.evaluate((secret) => {
      const out: string[] = [];
      const stores: Array<[string, Storage]> = [['localStorage', localStorage], ['sessionStorage', sessionStorage]];
      for (const [name, store] of stores) {
        for (let i = 0; i < store.length; i += 1) {
          const key = store.key(i) ?? '';
          if (key.includes(secret) || (store.getItem(key) ?? '').includes(secret)) out.push(`${name}:${key}`);
        }
      }
      return out;
    }, SECRET);
    expect(holders).toEqual([]);
  });

  // The same two routes without a server: from the connect form, before anyone is signed in.
  for (const { width, height } of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    test(`at ${width}px: the connect form opens the sample mode and the capture commands with the keyboard`, async ({ page }) => {
      const SECRET = 'e2e-connect-secret-91b2c4';
      const apiCalls: string[] = [];
      page.on('request', (r) => { if (new URL(r.url()).pathname.startsWith('/api/')) apiCalls.push(r.url()); });
      await page.setViewportSize({ width, height });
      await page.goto('/dashboard');
      await page.getByLabel('Session token').fill(SECRET);
      const before = apiCalls.length;

      const explore = page.getByRole('button', { name: 'Explore sample data', exact: true });
      await tabUntil(page, explore, 'Explore sample data');
      await page.keyboard.press('Enter');
      await expect(sampleMode(page).getByRole('heading', { level: 2, name: 'Sample mode: synthetic data, not your runs', exact: true }))
        .toBeFocused();
      await expect(page.getByRole('heading', { level: 1 })).toHaveCount(1);
      await expect(sampleMode(page)).not.toContainText(EVIDENCE_CLAIM);
      await page.keyboard.press('Tab');
      await page.keyboard.press('Enter');
      await expect(explore).toBeFocused();

      const capture = page.getByRole('button', { name: 'Capture a run', exact: true });
      await tabUntil(page, capture, 'Capture a run');
      await page.keyboard.press('Enter');
      const guide = page.getByTestId('connect-guide');
      await expect(guide).toBeVisible();
      await tabUntil(page, guide.getByRole('button', { name: 'Copy nova capture -- python agent.py', exact: true }), 'Copy capture');
      await tabUntil(page, guide.getByRole('button', { name: 'Copy nova serve --new-link --scope read', exact: true }), 'Copy read-only link');

      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth))
        .toBeLessThanOrEqual(1);
      const serious = await seriousViolations(page, 'main');
      expect(serious, JSON.stringify(serious, null, 2)).toEqual([]);
      expect(await page.locator('body').innerText()).not.toContain(SECRET);
      expect(page.url()).not.toContain(SECRET);
      expect(apiCalls.slice(before)).toEqual([]);
    });
  }
});
