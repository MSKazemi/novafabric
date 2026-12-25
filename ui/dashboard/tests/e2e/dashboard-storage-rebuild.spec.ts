/**
 * The Storage tab's metadata rebuild, in a real browser: a button only where the server says it
 * can open the store that holds the chain log, else the reason and the command to copy.
 *
 * SHOTS=<folder> also saves both states, in light and dark, at 1440 and 390 px.
 */
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { mockApi, gotoDashboard } from './fixtures/dashboard';

const STATES = {
  offered: { configured: true, backend: 's3' },
  'not-offered': { configured: false, backend: 'local' },
} as const;
const SIZES = [{ width: 1440, height: 900 }, { width: 390, height: 844 }];

/** Open the Storage tab and record every request that is not a read. */
async function openStorage(page: Page, state: keyof typeof STATES) {
  const sent: Array<{ path: string; body: unknown }> = [];
  page.on('request', (r) => {
    if (r.method() !== 'GET') sent.push({ path: new URL(r.url()).pathname, body: r.postDataJSON() });
  });
  await mockApi(page, {
    '/api/storage/stats': { body: { configured: false, backend_type: 'local-wal', rebuild_source: STATES[state] } },
    '/api/storage/manifest-chain': { body: { configured: false, entries: [] } },
    '/api/infra/collector': { body: { detected: false } },
    '/api/admin/rebuild-metadata-db': {
      body: { ok: true, capsules_found: 2, time_to_replay_seconds: 0.1, target_db: '/srv/nova/exports/nova-metadata-rebuild.db' },
    },
  });
  await gotoDashboard(page, 'tab=storage');
  await expect(page.getByRole('heading', { name: 'Recovery (destructive)' })).toBeVisible();
  return sent;
}

const rebuildButton = (page: Page) => page.getByRole('button', { name: 'Rebuild metadata DB' });
const reason = (page: Page) => page.getByRole('note', { name: 'Metadata rebuild: not available here' });

test('with a durable store: the dialog names its kind, with the keyboard only', async ({ page }) => {
  const sent = await openStorage(page, 'offered');
  await expect(reason(page)).toHaveCount(0);
  await rebuildButton(page).focus();
  await page.keyboard.press('Enter');
  const dialog = page.getByRole('dialog', { name: 'Rebuild metadata DB?' });
  await expect(dialog).toContainText("from the server's s3 store");
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(rebuildButton(page)).toBeFocused();
  expect(sent).toEqual([]);

  await page.keyboard.press('Enter');
  await dialog.getByRole('button', { name: 'Rebuild' }).focus();
  await page.keyboard.press('Enter');
  await expect(page.getByText('/srv/nova/exports/nova-metadata-rebuild.db')).toBeVisible();
  expect(sent).toEqual([{ path: '/api/admin/rebuild-metadata-db', body: { confirmed: true } }]);
});

test('without one: no button, the reason, and the command to copy', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  const sent = await openStorage(page, 'not-offered');
  await expect(reason(page)).toContainText('this server uses the in-memory local backend');
  await expect(rebuildButton(page)).toHaveCount(0);
  const copy = reason(page).getByRole('button', { name: /copy/i });
  await copy.focus();
  await page.keyboard.press('Enter');
  await expect
    .poll(() => page.evaluate(() => navigator.clipboard.readText()))
    .toBe('nova rebuild-metadata-db --backend <kind>');
  expect(sent).toEqual([]);
});

for (const state of Object.keys(STATES) as Array<keyof typeof STATES>) {
  for (const colorScheme of ['light', 'dark'] as const) {
    test(`${state}, ${colorScheme}: readable at 1440 and 390 px`, async ({ page }) => {
      await page.emulateMedia({ colorScheme, reducedMotion: 'reduce' });
      await page.setViewportSize(SIZES[0]);
      await openStorage(page, state);
      const section = page.locator('section').filter({ has: page.getByRole('heading', { name: 'Recovery (destructive)' }) });
      for (const size of SIZES) {
        await page.setViewportSize(size);
        await section.scrollIntoViewIfNeeded();
        await expect(state === 'offered' ? rebuildButton(page) : reason(page)).toBeVisible();
        expect(await section.evaluate((el) => el.scrollWidth <= el.clientWidth), `${size.width}px`).toBe(true);
        if (process.env.SHOTS) {
          await page.screenshot({ path: `${process.env.SHOTS}/storage-rebuild-${state}-${colorScheme}-${size.width}.png` });
        }
      }
      const { violations } = await new AxeBuilder({ page }).include('main').analyze();
      expect(violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')).toEqual([]);
    });
  }
}
