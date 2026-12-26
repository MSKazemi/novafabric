/**
 * Authenticated dashboard shell — boot, navigation, keyboard, command palette.
 *
 * Everything behind the token gate used to be untested end-to-end (see the
 * note at the top of dashboard-v08.spec.ts). These specs close that gap
 * without a `nova serve` process: the API is served from fixtures by
 * `tests/e2e/fixtures/dashboard.ts` and the connection is the one a Connect
 * stores (`seedConnection`); a `nova serve` link is exchanged, not stored.
 */
import { test, expect, type Page } from '@playwright/test';
import {
  TOKEN,
  mockApi,
  gotoDashboard,
  nav,
  seedConnection,
  revealTab,
  tabButton,
  groupHeader,
  urlParam,
} from './fixtures/dashboard';

/** The 7 information-architecture groups declared in Sidebar.NAV_GROUPS. */
const NAV_GROUP_LABELS = [
  'Overview',
  'Runs & Debug',
  'Govern & Promote',
  'Provenance & Trust',
  'Compliance',
  'Platform',
  'Reports & Export',
];

test.describe('boot (journey 1)', () => {
  test('a stored connection renders the authenticated shell, not ConnectPanel', async ({ page }) => {
    await mockApi(page);
    await gotoDashboard(page);

    await expect(tabButton(page, 'Home')).toHaveAttribute('aria-current', 'page');
    // ConnectPanel's token field must be gone once connected.
    await expect(page.getByPlaceholder('paste token from terminal')).toHaveCount(0);
  });

  test('a ticket link is exchanged, and only the page key is stored', async ({ page }) => {
    await mockApi(page, {
      '/api/session': { body: { expires_in: 28800, page_key: 'e2e-page-key' } },
    });
    await page.goto('/dashboard?ticket=e2e-ticket');
    await expect(nav(page)).toBeVisible();

    const stored = await page.evaluate(() => ({
      token: localStorage.getItem('novafabric.serve-token'),
      base: localStorage.getItem('novafabric.serve-base'),
    }));
    expect(stored.token).toBe('@cookie:e2e-page-key');
    expect(stored.base).toBe(new URL(page.url()).origin);
    expect(page.url()).not.toContain('ticket=');
  });

  test('a link that carries the token does not sign in, and is scrubbed', async ({ page }) => {
    await mockApi(page);
    await page.goto(`/dashboard?token=${TOKEN}`);

    await expect(page.getByPlaceholder('paste token from terminal')).toBeVisible();
    await expect(page.getByText(/carries the token is no longer accepted/i)).toBeVisible();
    await expect(nav(page)).toHaveCount(0);
    expect(page.url()).not.toContain('token=');
    expect(await page.evaluate(() => localStorage.getItem('novafabric.serve-token'))).toBeNull();
  });

  test('a rejected token offers offline, copy-only troubleshooting', async ({ page }) => {
    await mockApi(page, { '/api/runs': { status: 401, body: { detail: 'unauthorized' } } });
    await seedConnection(page);
    await page.goto('/dashboard');

    const help = page.getByRole('region', { name: 'Local troubleshooting' });
    await expect(help).toBeVisible();
    await expect(help.getByRole('button', { name: 'Copy nova doctor --troubleshoot' })).toBeVisible();
    await expect(help.getByRole('button', { name: 'Copy nova support-bundle' })).toBeVisible();
    await expect(help).toContainText('did not accept this session token');
    await expect(help.getByText(/nothing is uploaded automatically/i)).toBeVisible();
  });

  test('a rejected token falls back to ConnectPanel with an explanation', async ({ page }) => {
    // validateToken() probes /api/runs; a 401 there is the "wrong token" path.
    await mockApi(page, { '/api/runs': { status: 401, body: { detail: 'unauthorized' } } });
    await seedConnection(page);
    await page.goto('/dashboard');

    await expect(page.getByPlaceholder('paste token from terminal')).toBeVisible();
    await expect(page.getByText(/dashboard session ended/i)).toBeVisible();
    await expect(nav(page)).toHaveCount(0);
  });
});

test.describe('navigation (journey 2)', () => {
  test('all 7 sidebar groups render', async ({ page }) => {
    await mockApi(page);
    await gotoDashboard(page);

    for (const label of NAV_GROUP_LABELS) {
      await expect(groupHeader(page, label)).toBeVisible();
    }
  });

  test('clicking a tab switches the view and updates ?tab=', async ({ page }) => {
    await mockApi(page);
    await gotoDashboard(page);

    // Groups collapse by default — reveal the one holding Registry first.
    await revealTab(page, 'Registry');
    await tabButton(page, 'Registry').click();
    await expect(tabButton(page, 'Registry')).toHaveAttribute('aria-current', 'page');
    // Home is no longer the current tab. Note Overview stays open here:
    // `revealTab` probes by clicking group headers, which hands those groups to
    // the user, and the sidebar never auto-closes a group you opened yourself.
    // The auto-close path is pinned separately, with a gesture that does not
    // touch any header — see dashboard-sidebar.spec.ts.
    await expect(tabButton(page, 'Home')).not.toHaveAttribute('aria-current', 'page');
    // Breadcrumb in the top bar follows the active tab.
    await expect(page.getByRole('main').getByText('Registry', { exact: true }).first()).toBeVisible();
    await expect.poll(() => urlParam(page, 'tab')).toBe('registry');

    // Home is the default view, so it clears ?tab= instead of pinning it.
    await revealTab(page, 'Home');
    await tabButton(page, 'Home').click();
    await expect(tabButton(page, 'Home')).toHaveAttribute('aria-current', 'page');
    await expect.poll(() => urlParam(page, 'tab')).toBeNull();
  });

  test('a direct ?tab= deep link lands on that tab', async ({ page }) => {
    await mockApi(page);
    await gotoDashboard(page, 'tab=lineage');

    await expect(tabButton(page, 'Lineage')).toHaveAttribute('aria-current', 'page');
    await expect(page.getByRole('main').getByText('Lineage', { exact: true }).first()).toBeVisible();
    await expect.poll(() => urlParam(page, 'tab')).toBe('lineage');
  });

  test('an unknown ?tab= value falls back to Home', async ({ page }) => {
    await mockApi(page);
    await gotoDashboard(page, 'tab=not-a-tab');

    await expect(tabButton(page, 'Home')).toHaveAttribute('aria-current', 'page');
  });
});

test.describe('g-key shortcuts (journey 3)', () => {
  test('g then the tab key navigates', async ({ page }) => {
    await mockApi(page);
    await gotoDashboard(page);

    await page.keyboard.press('g');
    await page.keyboard.press('c');
    await expect(tabButton(page, 'Compliance')).toHaveAttribute('aria-current', 'page');

    await page.keyboard.press('g');
    await page.keyboard.press('r');
    await expect(tabButton(page, 'Runs')).toHaveAttribute('aria-current', 'page');
  });

  test('an unmapped second key after g does not navigate', async ({ page }) => {
    await mockApi(page);
    await gotoDashboard(page, 'tab=policy');

    await page.keyboard.press('g');
    await page.keyboard.press('0'); // no tab claims '0'
    await expect(tabButton(page, 'Policy')).toHaveAttribute('aria-current', 'page');
  });

  test('a shortcut typed inside an input does NOT navigate', async ({ page }) => {
    await mockApi(page);
    await gotoDashboard(page, 'tab=runs');

    const search = page.getByPlaceholder(/Search run_id/);
    await expect(search).toBeVisible();
    await search.click();
    // 'g' then 'c' would jump to Compliance from the document body.
    await search.pressSequentially('gc');

    await expect(search).toHaveValue('gc');
    await expect(tabButton(page, 'Runs')).toHaveAttribute('aria-current', 'page');
    // Compliance lives in a collapsed group after navigating to Runs, so the
    // button may not be in the DOM at all — either way it must not be current.
    await expect(tabButton(page, 'Compliance')).toHaveCount(0);
  });
});

/**
 * The 30 views as people have bookmarked and learned them: `?tab=` id, name, second key after g.
 * Written out, not read from Sidebar.tsx, so a renamed id or a moved key fails here.
 */
const LINKS: Array<[id: string, label: string, key: string]> = [
  ['home', 'Home', 'h'],
  ['analytics', 'Analytics', 'a'],
  ['cost', 'Cost', 'x'],
  ['dashboards', 'Dashboards', '4'],
  ['runs', 'Runs', 'r'],
  ['diff', 'Diff', 'd'],
  ['capture', 'Capture', 't'],
  ['registry', 'Registry', 'g'],
  ['governance', 'Governance', 'v'],
  ['eval', 'Eval', 'e'],
  ['risk', 'Risk', 'k'],
  ['policy', 'Policy', 'p'],
  ['holds', 'Holds', 'z'],
  ['lineage', 'Lineage', 'l'],
  ['kg', 'KG', 'n'],
  ['evidence', 'Evidence', 'w'],
  ['seal', 'Seal', 's'],
  ['spine', 'Spine', 'y'],
  ['audit', 'Audit', 'u'],
  ['compliance', 'Compliance', 'c'],
  ['incidents', 'Incidents', 'i'],
  ['schema', 'Schema', 'm'],
  ['infra', 'Infra', 'f'],
  ['storage', 'Storage', 'b'],
  ['ops', 'Ops', 'o'],
  ['alerts', 'Alerts', 'j'],
  ['admin', 'Admin', 'q'],
  ['commands', 'Commands', '1'],
  ['reports', 'Reports', '2'],
  ['export', 'Export', '3'],
];

test.describe('every view by its link and by its shortcut', () => {
  // An unknown id shows Home and leaves the address alone, so the address proves nothing here.
  const isOpen = (page: Page, label: string) =>
    expect(tabButton(page, label), label).toHaveAttribute('aria-current', 'page');

  test('each ?tab= link opens its own view', async ({ page }) => {
    test.setTimeout(180_000);
    expect(new Set(LINKS.map(([id]) => id)).size).toBe(30);
    await mockApi(page);
    for (const [id, label] of LINKS) {
      await gotoDashboard(page, `tab=${id}`);
      await isOpen(page, label);
    }
  });

  test('g and the key of each view open it and put its id in the address', async ({ page }) => {
    test.setTimeout(120_000);
    await mockApi(page);
    await gotoDashboard(page, 'tab=policy');
    for (const [id, label, key] of LINKS) {
      await page.keyboard.press('g');
      await page.keyboard.press(key);
      await isOpen(page, label);
      await expect.poll(() => urlParam(page, 'tab')).toBe(id === 'home' ? null : id);
    }
  });
});

test.describe('command palette (journey 5)', () => {
  test('Ctrl+K opens it, typing filters, Escape closes', async ({ page }) => {
    await mockApi(page);
    await gotoDashboard(page);

    await page.keyboard.press('Control+k');
    const palette = page.getByRole('dialog', { name: 'Command palette' });
    await expect(palette).toBeVisible();

    // Unfiltered: every nav target is offered.
    await expect(palette.getByRole('option', { name: 'Lineage', exact: false }).first()).toBeVisible();
    await expect(palette.getByRole('option', { name: /^Home/ })).toHaveCount(1);

    const input = palette.getByRole('combobox', { name: 'Search commands' });
    await input.fill('lineage');
    await expect(palette.getByRole('option', { name: /Lineage/ }).first()).toBeVisible();
    await expect(palette.getByRole('option', { name: /^Home/ })).toHaveCount(0);

    await page.keyboard.press('Escape');
    await expect(palette).toBeHidden();
  });

  test('selecting a palette entry navigates', async ({ page }) => {
    await mockApi(page);
    await gotoDashboard(page);

    await page.keyboard.press('Control+k');
    const palette = page.getByRole('dialog', { name: 'Command palette' });
    await palette.getByRole('combobox', { name: 'Search commands' }).fill('lineage');
    await palette.getByRole('option', { name: /Lineage/ }).first().click();

    await expect(palette).toBeHidden();
    await expect(tabButton(page, 'Lineage')).toHaveAttribute('aria-current', 'page');
  });
});
