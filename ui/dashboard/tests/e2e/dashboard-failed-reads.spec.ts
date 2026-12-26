/**
 * A read that was refused, failed or left older rows on screen reads the same in every view,
 * in a real browser: its words, a retry that asks again, axe, and no sideways scroll on a phone.
 */
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { gotoDashboard, mockApi, type RouteTable } from './fixtures/dashboard';
import { expectStateColour, expectTokensUnread } from './fixtures/look';
import { pageLevelOverflow } from './fixtures/overflow';

const REASON = "scope 'read' required; this credential holds 'audit' and is limited to the workspace research-and-development";
const refused = { status: 403, body: { detail: REASON } };
const down = { status: 500, body: { detail: 'the index is not available' } };

// Not Capture: its list is /api/runs, which also signs the page in, so a failure there never opens the tab.
const FAILED: Array<{ tab: string; routes: RouteTable; headline: string; never: RegExp }> = [
  { tab: 'holds', routes: { '/api/holds': refused }, headline: 'Refused: legal holds', never: /no active/i },
  { tab: 'risk', routes: { '/api/governance/vocabularies': refused }, headline: 'Refused: the vocabularies', never: /No vocabularies loaded/ },
  { tab: 'runs', routes: { '/api/runs/search': down }, headline: 'Could not load the runs list', never: /No capsules yet/ },
  { tab: 'evidence', routes: { '/api/evidence': refused }, headline: 'Refused: the evidence bundles', never: /No evidence bundles found/ },
];

async function expectAccessible(page: Page) {
  const { violations } = await new AxeBuilder({ page }).analyze();
  const serious = violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
  expect(serious.map((v) => ({ id: v.id, targets: v.nodes.map((n) => n.target.join(' ')) }))).toEqual([]);
}

for (const width of [1440, 390]) {
  for (const colorScheme of ['dark', 'light'] as const) {
    test(`failed reads at ${width} px, ${colorScheme}`, async ({ page }, info) => {
      test.setTimeout(120_000);
      await page.setViewportSize({ width, height: 900 });
      await page.emulateMedia({ colorScheme });
      for (const { tab, routes, headline, never } of FAILED) {
        await page.unrouteAll();
        await mockApi(page, routes);
        await gotoDashboard(page, `tab=${tab}`);
        const alert = page.getByRole('main').getByRole('alert').filter({ hasText: headline });
        await expect(alert).toBeVisible();
        await expect(page.getByRole('main').getByText(never)).toHaveCount(0);
        const { scrollWidth, clientWidth, offenders } = await pageLevelOverflow(page);
        expect(scrollWidth, offenders.join('\n')).toBeLessThanOrEqual(clientWidth);
        await expectAccessible(page);
        await page.screenshot({ path: info.outputPath(`${tab}-${width}-${colorScheme}.png`), animations: 'disabled' });
      }
    });
  }
}

test('a failed refresh keeps the holds, calls them stale, and Retry asks again', async ({ page }, info) => {
  const holds = {
    total_active: 1,
    registries: [{
      name: 'main',
      holds: [{ hold_id: 'hold-77', registry: 'main', reason: 'litigation', duration_days: null, created_at: '2026-10-01T00:00:00', released_at: null }],
    }],
  };
  let up = true;
  await mockApi(page);
  await page.route((url) => url.pathname === '/api/holds', (route) =>
    route.fulfill(up ? { json: holds } : { status: 500, json: { detail: 'the registry is locked' } }));
  await gotoDashboard(page, 'tab=holds');
  const main = page.getByRole('main');
  await expect(main.getByText('hold-77')).toBeVisible();

  up = false;
  await main.getByRole('button', { name: 'refresh', exact: true }).click();
  const stale = main.getByRole('alert').filter({ hasText: 'Stale: could not refresh legal holds' });
  await expect(stale).toContainText('the registry is locked');
  await expect(main.getByText('hold-77')).toBeVisible();
  await expectAccessible(page);
  await page.screenshot({ path: info.outputPath('holds-stale.png'), animations: 'disabled' });

  up = true;
  const retry = stale.getByRole('button', { name: 'Retry loading legal holds' });
  await retry.focus();
  await page.keyboard.press('Enter');
  await expect(stale).toHaveCount(0);
  await expect(main.getByText('hold-77')).toBeVisible();
});

for (const width of [1440, 390]) {
  test(`a refused refresh removes the tokens and roles from Admin at ${width} px`, async ({ page }, info) => {
    let allowed = true;
    await page.setViewportSize({ width, height: 900 });
    await mockApi(page, { '/api/admin/roles': { body: { server_mode: false, roles: [], message: 'local mode' } } });
    await page.route((url) => url.pathname === '/api/admin/tokens', (route) => route.fulfill(allowed
      ? { json: { session_token_fingerprint: 'fp-session', tokens: [{ fingerprint: 'fp-old', label: 'old-laptop', created_at: '2026-10-01T00:00:00', revoked: false }] } }
      : { status: 403, json: { detail: REASON } }));
    await page.clock.install();
    await gotoDashboard(page, 'tab=admin');
    const main = page.getByRole('main');
    await expect(main.getByText('old-laptop')).toBeVisible();

    allowed = false;
    await page.clock.runFor(31_000); // the tab reads again every 30 s
    await expect(main.getByRole('alert').filter({ hasText: 'Refused: tokens and roles' })).toBeVisible();
    await expect(main.getByText('old-laptop')).toHaveCount(0);
    await expect(main.getByText('fp-session')).toHaveCount(0);
    const { scrollWidth, clientWidth, offenders } = await pageLevelOverflow(page);
    expect(scrollWidth, offenders.join('\n')).toBeLessThanOrEqual(clientWidth);
    await expectAccessible(page);
    await page.screenshot({ path: info.outputPath(`admin-refused-${width}.png`), animations: 'disabled' });
  });
}

for (const width of [1440, 390]) {
  test(`a refused refresh removes the audit entries at ${width} px, any other failure keeps them`, async ({ page }, info) => {
    const entry = {
      audit_id: 'a1', action: 'register_asset', cli_equivalent: 'nova register spec.yaml', result: 'ok',
      ts: '2026-12-01T10:00:00Z', actor_token_fp: 'fp', args: { path: 'spec.yaml' },
    };
    let answer: { status?: number; json: unknown } = { json: { entries: [entry], count: 1, next_cursor: null } };
    await page.setViewportSize({ width, height: 900 });
    await mockApi(page);
    await page.route((url) => url.pathname === '/api/audit', (route) => route.fulfill(answer));
    await gotoDashboard(page, 'tab=audit');
    const main = page.getByRole('main');
    const refresh = main.getByRole('button', { name: 'refresh', exact: true });
    await expect(main.getByText('$ nova register spec.yaml')).toBeVisible();

    for (const [name, next, headline, rows] of [
      ['stale', { status: 500, json: { detail: 'the log is locked' } }, 'Stale: could not refresh the audit log', true],
      ['refused', { status: 403, json: { detail: REASON } }, 'Refused: the audit log', false],
    ] as const) {
      answer = next;
      await refresh.click();
      await expect(main.getByRole('alert').filter({ hasText: headline })).toBeVisible();
      await expect(main.getByText('$ nova register spec.yaml')).toHaveCount(rows ? 1 : 0);
      const { scrollWidth, clientWidth, offenders } = await pageLevelOverflow(page);
      expect(scrollWidth, offenders.join('\n')).toBeLessThanOrEqual(clientWidth);
      await expectAccessible(page);
      await page.screenshot({ path: info.outputPath(`audit-${name}-${width}.png`), animations: 'disabled' });
    }
  });
}

for (const colorScheme of ['dark', 'light'] as const) {
  test(`refused, failed and empty reads take their colour from the state tokens and look as before, ${colorScheme}`, async ({ page }) => {
    await page.emulateMedia({ colorScheme });
    const main = page.getByRole('main');
    for (const [tab, routes, text, state, base] of [
      ['risk', { '/api/governance/vocabularies': refused }, 'Refused: the vocabularies', '--color-state-denied', '--color-status-failure'],
      ['runs', { '/api/runs/search': down }, 'Could not load the runs list', '--color-state-error', '--color-status-failure'],
      ['audit', { '/api/audit': { body: { entries: [], count: 0, next_cursor: null } } }, /No audit entries/, '--color-state-empty', '--color-text-muted'],
    ] as const) {
      await page.unrouteAll();
      await mockApi(page, routes);
      await gotoDashboard(page, `tab=${tab}`);
      await expectStateColour(main.getByText(text).first(), state, base);
      await expectTokensUnread(page);
    }
  });
}
