/**
 * Admin → Issue token, in a real browser. The server shows a new token once, so while it is
 * on screen nothing a person does by habit may take it away: Escape, a click outside, a `g`
 * shortcut, or a jump to another view through the command palette. Only Done closes the window.
 */
import { test, expect, type Page } from '@playwright/test';
import { mockApi, gotoDashboard, tabButton } from './fixtures/dashboard';

// Not a real token, and built from two pieces so that no scanner takes it for one.
const VALUE = ['one-time', 'value'.repeat(16)].join('-');

async function openAdmin(page: Page) {
  await mockApi(page, {
    '/api/admin/tokens': { body: { tokens: [], session_token_fingerprint: 'fp-test' } },
    '/api/admin/roles': { body: { server_mode: false, roles: [], message: 'Roles are not configured in local mode.' } },
  });
  await page.route('**/api/admin/tokens', (route) => (route.request().method() === 'POST'
    ? route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({ token: VALUE, fingerprint: 'fp-new', warning: 'Copy it now: it is not shown again.' }),
    })
    : route.fallback()));
  await gotoDashboard(page, 'tab=admin');
  await page.getByRole('button', { name: '+ issue token' }).click();
  return page.getByRole('dialog', { name: 'Issue new token', exact: true });
}

test('before issuing, Escape closes the window and focus returns to its button', async ({ page }) => {
  const dialog = await openAdmin(page);
  await expect(dialog.getByRole('textbox', { name: 'Label' })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole('button', { name: '+ issue token' })).toBeFocused();
});

test('a token on screen stays until Done, with the keyboard only', async ({ page }) => {
  const dialog = await openAdmin(page);
  await page.keyboard.press('Enter');
  await expect(page.getByRole('dialog', { name: 'Issue new token?' })).toBeVisible();
  await page.keyboard.press('Tab'); // focus starts on Cancel
  await page.keyboard.press('Enter');

  const token = dialog.getByText(VALUE, { exact: true });
  await expect(token).toBeVisible();
  // All of it, not cut off with an ellipsis.
  expect(await token.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  await expect(dialog.getByRole('button', { name: 'copy' })).toBeFocused();

  await page.keyboard.press('Escape');
  await page.mouse.click(5, 5);
  await page.keyboard.press('Control+k');
  await page.keyboard.press('g');
  await page.keyboard.press('r');
  await expect(page.getByRole('dialog', { name: 'Command palette' })).toHaveCount(0);
  await expect(tabButton(page, 'Admin')).toHaveAttribute('aria-current', 'page');
  await expect(token).toBeVisible();

  await dialog.getByRole('button', { name: 'Done' }).focus();
  await page.keyboard.press('Enter');
  await expect(dialog).toHaveCount(0);
  // With no dialog open the palette opens again.
  await page.keyboard.press('Control+k');
  await expect(page.getByRole('dialog', { name: 'Command palette' })).toBeVisible();
});
