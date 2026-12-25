/**
 * The writes of the Admin tab that one click used to send: migrate a capsule, index runs, assign
 * and revoke a role. In a real browser, with the keyboard only: the dialog comes first, leaving
 * it sends nothing and gives the focus back, and it can be read whole on a phone.
 */
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { mockApi, gotoDashboard } from './fixtures/dashboard';

interface Write {
  button: string;
  title: string;
  fill: (page: Page) => Promise<void>;
  request: { method: string; path: string; body: unknown };
  command: string;
}

const LONG = '/srv/novafabric/exports/a-long-folder-name-that-does-not-fit/on-one-line-of-a-phone/capsule-v100';

const WRITES: Write[] = [
  {
    button: 'Migrate capsule',
    title: 'Migrate capsule?',
    fill: async (page) => {
      await page.getByLabel('Source path (v0.1.x capsule directory)').fill('/srv/old');
      await page.getByLabel('Output path (must not already exist)').fill(LONG);
    },
    request: { method: 'POST', path: '/api/capsule-migrate', body: { source: '/srv/old', output: LONG } },
    command: `nova migrate /srv/old --output ${LONG}`,
  },
  {
    button: 'Ingest',
    title: 'Ingest all runs?',
    fill: (page) => page.getByLabel('Re-index all').check(),
    request: { method: 'POST', path: '/api/ingest-capsule', body: { all: true } },
    command: 'nova ingest-capsule --all',
  },
  {
    button: 'Assign',
    title: 'Assign role?',
    fill: (page) => page.getByLabel('Subject (user / token fingerprint) to assign').fill('ann@example.com'),
    request: { method: 'POST', path: '/api/admin/roles', body: { subject: 'ann@example.com', role: 'reader' } },
    command: 'nova server assign-role ann@example.com reader',
  },
  {
    button: 'Revoke',
    title: 'Revoke role?',
    fill: (page) => page.getByLabel('Subject (user / token fingerprint) to revoke').fill('ann@example.com'),
    request: { method: 'DELETE', path: '/api/admin/roles/ann%40example.com/reader', body: null },
    command: 'nova server revoke-role ann@example.com reader',
  },
];

/** Open the Admin tab and record every request that is not a read. */
async function openAdmin(page: Page) {
  const sent: Array<{ method: string; path: string; body: unknown }> = [];
  page.on('request', (r) => {
    if (r.method() !== 'GET') sent.push({ method: r.method(), path: new URL(r.url()).pathname, body: r.postDataJSON() });
  });
  await mockApi(page, {
    '/api/admin/tokens': { body: { tokens: [], session_token_fingerprint: 'fp-test' } },
    '/api/admin/roles': { body: { server_mode: false, roles: [], message: 'Roles are not configured in local mode.' } },
    '/api/admin/roles/ann%40example.com/reader': { body: { ok: true, subject: 'ann@example.com', role: 'reader' } },
    '/api/ingest-capsule': { body: { ok: true, indexed: 3 } },
    '/api/capsule-migrate': { body: { ok: true, source: '/srv/old', output: LONG, note: 'Migration complete' } },
  });
  await gotoDashboard(page, 'tab=admin');
  return sent;
}

for (const w of WRITES) {
  test(`${w.title} is asked before anything is sent, with the keyboard only`, async ({ page }) => {
    const sent = await openAdmin(page);
    await w.fill(page);
    const button = page.getByRole('button', { name: w.button, exact: true });
    const dialog = page.getByRole('dialog', { name: w.title });

    await button.focus();
    await page.keyboard.press('Enter');
    await expect(dialog.getByText(w.command, { exact: true })).toBeVisible();
    await expect(dialog.getByRole('button', { name: 'Cancel' })).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(dialog).toHaveCount(0);
    await expect(button).toBeFocused();
    expect(sent).toEqual([]);

    await page.keyboard.press('Enter');
    await expect(dialog).toBeVisible();
    await page.keyboard.press('Tab');
    await expect(dialog.getByRole('button', { name: w.button })).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(dialog).toHaveCount(0);
    await expect(button).toBeFocused();
    expect(sent).toEqual([w.request]);
  });
}

for (const colorScheme of ['light', 'dark'] as const) {
  test(`on a phone the dialogs show the whole command, ${colorScheme}`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.emulateMedia({ colorScheme });
    await openAdmin(page);
    for (const w of WRITES) {
      await w.fill(page);
      await page.getByRole('button', { name: w.button, exact: true }).click();
      const dialog = page.getByRole('dialog', { name: w.title });
      const command = dialog.getByText(w.command, { exact: true });
      await expect(command).toBeVisible();
      expect(await command.evaluate((el) => el.scrollWidth <= el.clientWidth), w.command).toBe(true);
      expect(await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth), w.title).toBe(true);
      const { violations } = await new AxeBuilder({ page }).include('[role="dialog"]').analyze();
      expect(violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')).toEqual([]);
      await page.keyboard.press('Escape');
      await expect(dialog).toHaveCount(0);
    }
  });
}
