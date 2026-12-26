/**
 * Diff → Drift: from the command palette to the copied line that measures a change between two
 * runs, with the keyboard only; the actions and time of that task; one alerts read and no write;
 * no sideways scroll and no serious axe finding at 1440 and 390 px in both themes.
 */
import { test, expect, type Locator, type Page, type TestInfo } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { dirname, join } from 'node:path';
import { gotoDashboard, mockApi, urlParam } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';

const ALERT = {
  id: 'a1', timestamp: '2026-12-25T10:00:00Z', event_type: 'ops.drift.detected', severity: 'warning',
  subject: 'drift:output:score:a-very-long-score-name-that-has-to-wrap-on-a-narrow-screen', outcome: 'delivered',
  endpoint_id: 'ops', attempts: 1,
};

const LINE = 'nova drift collect --capsules ./capsules --emit fingerprint --run run-002 --baseline-run run-001 '
  + '--threshold 0.2 --json > fingerprint.json';

/** Beside the run's JSON report when there is one (the test VM copies that folder back). */
function pictureFile(info: TestInfo, name: string): string {
  const report = process.env.PLAYWRIGHT_JSON_OUTPUT_NAME;
  return report ? join(dirname(report), 'pictures', `${name}.png`) : info.outputPath(`${name}.png`);
}

async function open(page: Page, query: string) {
  await mockApi(page, {
    '/api/alerts/recent': { body: { alerts: [ALERT], total: 1, alerting_configured: true, truncated: false } },
  });
  await gotoDashboard(page, query);
}

/** Press Tab until `target` has the focus; every press is one action of the task. */
async function reach(page: Page, target: Locator, max = 80): Promise<number> {
  for (let presses = 1; presses <= max; presses += 1) {
    await page.keyboard.press('Tab');
    if (await target.evaluate((el) => el === document.activeElement).catch(() => false)) return presses;
  }
  throw new Error(`${String(target)} not reached with Tab in ${max} stops`);
}

test('keyboard only: palette to the copied line that measures two runs', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  const writes: string[] = [];
  page.on('request', (r) => {
    const { pathname } = new URL(r.url());
    if (pathname.startsWith('/api/') && r.method() !== 'GET' && pathname !== '/api/stream-ticket') writes.push(pathname);
  });
  await open(page, 'tab=home');
  const started = Date.now();
  let actions = 0;
  const press = async (key: string) => { await page.keyboard.press(key); actions += 1; };
  const type = async (text: string) => { await page.keyboard.type(text); actions += 1; };
  const field = (name: string) => page.getByRole('textbox', { name, exact: true });

  await press('Control+k');
  await type('Diff › Drift');
  await expect(page.getByRole('option', { selected: true })).toContainText('Diff › Drift');
  await press('Enter');
  await expect(page.locator('#main-content')).toBeFocused();
  await expect(page.getByRole('list', { name: 'Recorded drift alerts' })).toContainText('Drift recorded');

  for (const [name, value] of [
    ['Baseline run', 'run-001'], ['Candidate run', 'run-002'], ['Capsule directory', './capsules'], ['Threshold', '0.2'],
  ] as const) {
    actions += await reach(page, field(name));
    await type(value);
  }
  actions += await reach(page, page.getByRole('button', { name: `Copy ${LINE}` }));
  await press('Enter');
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe(LINE);
  console.log(`a line that measures two runs: ${actions} actions, ${((Date.now() - started) / 1000).toFixed(1)}s`);
  expect(writes).toEqual([]);
});

test('the Diff view leads to drift and back, and choosing Diff again leaves it', async ({ page }) => {
  await open(page, 'tab=diff');
  const check = page.getByRole('button', { name: 'Check for drift' });
  await check.focus();
  await page.keyboard.press('Enter');
  await expect.poll(() => urlParam(page, 'sub')).toBe('drift');
  await page.goBack();
  await expect.poll(() => urlParam(page, 'sub')).toBeNull();
  await expect(check).toBeVisible();
  await check.click();
  await page.getByRole('navigation').getByRole('button', { name: /^Diff\b/ }).click();
  await expect.poll(() => urlParam(page, 'sub')).toBeNull();
  await expect(check).toBeVisible();
});

for (const scheme of ['light', 'dark'] as const) {
  for (const [width, height] of [[1440, 900], [390, 844]] as const) {
    test(`at ${width}px, ${scheme}: no sideways scroll and no serious axe finding`, async ({ page }) => {
      test.setTimeout(120_000);
      await page.emulateMedia({ colorScheme: scheme });
      await page.setViewportSize({ width, height });
      await open(page, 'tab=diff&sub=drift');
      const check = async (state: string) => {
        expect((await pageLevelOverflow(page)).offenders, state).toEqual([]);
        const { violations } = await new AxeBuilder({ page }).analyze();
        expect(violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')
          .map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`), state).toEqual([]);
      };
      await expect(page.getByRole('list', { name: 'Recorded drift alerts' })).toBeVisible();
      await check('two runs');
      await page.screenshot({ path: pictureFile(test.info(), `drift-${width}-${scheme}`), fullPage: true });
      await page.getByRole('radio', { name: 'Two periods' }).click();
      await check('two periods');
      await page.getByRole('radio', { name: 'Low scores' }).click();
      await check('low scores');
    });
  }
}
