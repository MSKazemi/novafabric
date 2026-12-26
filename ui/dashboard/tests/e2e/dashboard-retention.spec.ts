/**
 * Storage → Retention, on a server started with `--console-read`: keyboard only from the registry
 * to the dry run and one capsule explained, three reads and no write, no control that applies, a
 * server without the reads says so, and no sideways page scroll at 1440 and 390 px in both themes.
 */
import { test, expect, type Locator, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { gotoDashboard, mockApi, VERSION } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';

const WITH_READS = {
  ...VERSION,
  capabilities: [...VERSION.capabilities, ...VERSION.flag_dependent.filter((name) => name.startsWith('console_read_'))],
};
const unknown = { unreadable_capsules: ['run-2026-11-30-damaged'], redaction_manifest_unreadable: [] };
const read = (operation: string, result: unknown, warnings: string[] = []) => ({ operation, result, truncated: false, warnings });
const record = (item: string, over: Record<string, unknown> = {}) => ({
  item_id: item, binding_id: 'logs-30d', action: 'purge', outcome: 'dry-run', due_at: '2026-12-01T00:00:00+00:00', ...over,
});
const STATUS = read('retention.status', {
  registry: 'prod', include_capture_capsules: false, capture_capsules_enumerated: 3, unknown_subjects: unknown,
  bindings: [{
    binding_id: 'logs-30d', action: 'purge', due_now: 2, held: 1, due_now_refused: 1,
    excluded_capture_capsules: 0, next_due_at: '2027-01-02T00:00:00+00:00',
  }],
});
const PLAN = read('retention.plan', {
  mode: 'dry-run', registry: 'prod', unknown_subjects: unknown,
  due: [record('01JABCDEFGHJKMNPQRSTVWXYZ0')],
  held: [record('01JABCDEFGHJKMNPQRSTVWXYZ1', { outcome: 'skipped', reason: 'legal_hold_active' })],
  capture_capsules: { included: false, enumerated: 3, excluded: [], notice: null },
});
const EXPLAIN = read('retention.explain', {
  registry: 'prod', item_id: '01JABCDEFGHJKMNPQRSTVWXYZ1', created_at: '2026-10-01T00:00:00+00:00', manifest: 'capsule.yaml',
  swept_by_apply: true, expired: false, active_legal_holds: ['case-7'], worm_locked_until: null,
  binding_holds: [], binding_holds_unknown: [],
  matched_bindings: [{ binding_id: 'logs-30d', action: 'purge', due_at: '2026-10-31T00:00:00+00:00', due_now: true }],
});

async function open(page: Page, serves: boolean) {
  await mockApi(page, {
    '/api/console/read/retention-status': { body: STATUS },
    '/api/console/read/retention-plan': { body: PLAN },
    '/api/console/read/retention-explain': { body: EXPLAIN },
    ...(serves ? { '/api/version': { body: WITH_READS } } : {}),
  });
  await gotoDashboard(page, 'tab=storage');
  await expect(page.getByRole('heading', { name: 'Retention (experimental)' })).toBeVisible();
  return page.locator('section[aria-labelledby="retention-title"]');
}

async function tabTo(page: Page, target: Locator) {
  for (let presses = 0; presses < 60; presses += 1) {
    if (await target.evaluate((el) => el === document.activeElement)) return;
    await page.keyboard.press('Tab');
  }
  throw new Error('not reachable with Tab');
}

test('keyboard only: the dry run of a registry and one capsule explained, with no write', async ({ page }) => {
  const section = await open(page, true);
  const calls: string[] = [];
  page.on('request', (r) => {
    const url = new URL(r.url());
    if (url.pathname.startsWith('/api/console/') || r.method() !== 'GET') calls.push(`${r.method()} ${url.pathname}`);
  });
  await section.getByLabel('Registry', { exact: true }).focus();
  await page.keyboard.type('prod');
  await page.keyboard.press('Enter');
  // One capsule could not be read, so both counts are lower bounds.
  await expect(section.getByTestId('retention-verdict')).toContainText('Apply would act on at least 1 capsule · at least 1 held back');
  await expect(section.getByRole('table', { name: 'Plan (dry run)' })).toContainText('legal_hold_active');
  await expect(section.getByTestId('retention-unknown')).toContainText('run-2026-11-30-damaged');
  await tabTo(page, section.getByLabel('Capsule id'));
  await page.keyboard.type('01JABCDEFGHJKMNPQRSTVWXYZ1');
  await page.keyboard.press('Enter');
  await expect(section.getByTestId('retention-explanation')).toContainText('case-7');
  // The one button that names apply copies the command; no control runs it.
  await expect(section.getByRole('button', { name: /apply/i })).toHaveAccessibleName(/^copy nova retention apply/);
  expect(calls).toEqual([
    'POST /api/console/read/retention-status',
    'POST /api/console/read/retention-plan',
    'POST /api/console/read/retention-explain',
  ]);
});

test('a server without the reads offers no form and keeps the commands', async ({ page }) => {
  const section = await open(page, false);
  await expect(section.getByRole('button', { name: 'Preview retention' })).toHaveCount(0);
  await expect(section.getByTestId('feature-unavailable')).toContainText('nova serve --experimental --console-read');
  await expect(section).toContainText('nova retention apply');
});

test('a refused read says so and is retried from the keyboard', async ({ page }) => {
  const section = await open(page, true);
  await page.route('**/api/console/read/retention-status', (route) => route.fulfill({
    status: 403, contentType: 'application/json', body: JSON.stringify({ detail: 'needs scope read' }),
  }));
  await section.getByLabel('Registry', { exact: true }).fill('prod');
  await section.getByLabel('Registry', { exact: true }).press('Enter');
  await expect(section.getByRole('alert')).toContainText('Refused: the retention preview');
  await tabTo(page, section.getByRole('button', { name: 'Retry loading the retention preview' }));
  const again = page.waitForRequest('**/api/console/read/retention-status');
  await page.keyboard.press('Enter');
  await again;
});

for (const [width, height] of [[1440, 900], [390, 844]] as const) {
  for (const scheme of ['dark', 'light'] as const) {
    test(`the dry run fits ${width}px, ${scheme}`, async ({ page }, info) => {
      await page.setViewportSize({ width, height });
      await page.addInitScript((value) => localStorage.setItem('novafabric.theme', value), scheme);
      await page.emulateMedia({ colorScheme: scheme });
      const section = await open(page, true);
      await section.getByLabel('Registry', { exact: true }).fill('prod');
      await section.getByRole('button', { name: 'Preview retention' }).click();
      await expect(section.getByTestId('retention-verdict')).toContainText('Apply would act on');
      expect((await pageLevelOverflow(page)).offenders).toEqual([]);
      const results = await new AxeBuilder({ page }).include('section[aria-labelledby="retention-title"]').analyze();
      expect(results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')).toEqual([]);
      await section.getByTestId('retention-verdict').scrollIntoViewIfNeeded();
      await info.attach(`retention-${width}-${scheme}`, { body: await page.screenshot(), contentType: 'image/png' });
    });
  }
}
