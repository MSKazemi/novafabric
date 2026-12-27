/**
 * When the dashboard cannot connect, or the server is unwell: the way back, with the
 * keyboard only and as a screen reader is told about it, on a phone, a tablet and a
 * desktop width in both themes.
 *
 * The states are answers of a mocked server: nothing listening, no answer within the
 * deadline, a refused token (401), a refused request (403), a failing `nova doctor`
 * report, and a server that stops answering while the dashboard is open. The same
 * outage against a real `nova serve` is in tests/live/connection-outage.spec.ts.
 *
 * "As a screen reader is told" means the roles, names, descriptions and live regions
 * the browser exposes. No screen reader runs here, and this is not a conformance claim.
 */
import { test, expect, type Locator, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { TOKEN, gotoDashboard, mockApi, nav } from './fixtures/dashboard';
import { expectVisibleStop, readFocus, tabTo } from './fixtures/keyboard';
import { pageLevelOverflow } from './fixtures/overflow';
import { keepPictures } from './fixtures/pictures';

const WIDTHS = [390, 768, 1440] as const;
const THEMES = ['light', 'dark'] as const;

const WHY = 'the policy binary was not found in any directory on PATH, so policy checks cannot run on this machine';
const UNHEALTHY = {
  ok: false,
  checks: [
    { name: 'capsule_dir', ok: true, detail: '/tmp/capsules' },
    { name: 'opa_binary', ok: false, detail: WHY },
  ],
};
const HEALTHY = { ok: true, checks: UNHEALTHY.checks.map((c) => ({ ...c, ok: true, detail: 'ready' })) };

/** `up` answers from the mock table; `gone` refuses the connection; `silent` never answers. */
type Mode = 'up' | 'gone' | 'silent' | 401 | 403;

/** The mocked server, with a state the test can change while the page is open. */
async function mockServer(page: Page) {
  const server: { mode: Mode; doctor: typeof UNHEALTHY } = { mode: 'up', doctor: UNHEALTHY };
  await mockApi(page, {
    '/api/admin/tokens': { body: { tokens: [], session_token_fingerprint: 'fp-test' } },
    '/api/admin/roles': { body: { server_mode: false, roles: [], message: 'Roles are not configured in local mode.' } },
  });
  // Registered last, so it is asked first; `fallback` hands the request to the table above.
  await page.route((url) => url.pathname.startsWith('/api/'), async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (server.mode === 'gone') return route.abort('connectionrefused');
    if (server.mode === 'silent') return undefined;
    // The token check reads the run list; the health read before it needs no token.
    if (typeof server.mode === 'number' && path === '/api/runs') {
      return route.fulfill({ status: server.mode, contentType: 'application/json', body: '{"detail":"refused"}' });
    }
    if (path === '/api/doctor') {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(server.doctor) });
    }
    return route.fallback();
  });
  return server;
}

/** Set the size and theme of a matrix cell, and record what the page copies. */
async function setCell(page: Page, width: number, theme: string): Promise<void> {
  await page.setViewportSize({ width, height: 900 });
  await page.emulateMedia({ colorScheme: theme === 'dark' ? 'dark' : 'light' });
  await page.addInitScript((t) => {
    try { localStorage.setItem('novafabric.theme', t); } catch { /* storage unavailable */ }
    const copied: string[] = [];
    Object.defineProperty(window, '__copied', { value: copied });
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: async (text: string) => { copied.push(text); } },
    });
  }, theme);
}

const copiedCommands = (page: Page) =>
  page.evaluate(() => (window as unknown as { __copied: string[] }).__copied);

const help = (page: Page) => page.getByRole('region', { name: 'Local troubleshooting' });
const connectButton = (page: Page) => page.getByRole('button', { name: /^Connect/ });

/** The page fits its width, its theme is on, and axe finds nothing serious. */
async function expectReadable(page: Page, theme: string, step: string): Promise<void> {
  await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
  const overflow = await pageLevelOverflow(page);
  expect(overflow.scrollWidth, `${step}: ${overflow.offenders.join(' | ')}`).toBeLessThanOrEqual(overflow.clientWidth + 1);
  const { violations } = await new AxeBuilder({ page }).analyze();
  const serious = violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
  expect(serious, `${step}: ${JSON.stringify(serious)}`).toEqual([]);
}

/** Copy with Enter twice: each result is announced, although the words are the same. */
async function copyTwice(page: Page, button: Locator, command: string): Promise<void> {
  const status = help(page).getByRole('status');
  await page.keyboard.press('Enter');
  await expect(status).toHaveText(`${command} copied.`);
  const first = await status.evaluate((el) => el.textContent);
  await page.keyboard.press('Enter');
  await expect.poll(() => status.evaluate((el) => el.textContent), 'the second copy is announced').not.toBe(first);
  await expect(status).toHaveText(`${command} copied.`);
  await expect(button).toBeFocused();
  expect(await copiedCommands(page)).toEqual([command, command]);
}

/** Every way the connect form can fail, what it says, and what the help says. */
const FAILURES: Array<{ name: string; picture: string; mode: Mode; message: RegExp; guidance: string }> = [
  { name: 'disconnected', picture: 'disconnected', mode: 'gone', message: /Could not connect: /, guidance: 'The dashboard is not connected' },
  { name: 'denied (401)', picture: 'denied-401', mode: 401, message: /token rejected/, guidance: 'did not accept this session token' },
  { name: 'refused (403)', picture: 'refused-403', mode: 403, message: /validation failed/, guidance: 'refused this request (HTTP 403)' },
  { name: 'timeout', picture: 'timeout', mode: 'silent', message: /did not answer within 30 s/, guidance: 'did not answer in time' },
];

for (const width of WIDTHS) {
  for (const theme of THEMES) {
    const cell = `${width}px ${theme}`;

    test(`connect fails, help, retry with the keyboard only: ${cell}`, async ({ page }, testInfo) => {
      test.setTimeout(120_000);
      await setCell(page, width, theme);
      await page.clock.install();
      const server = await mockServer(page);

      for (const { name, picture, mode, message, guidance } of FAILURES) {
        await test.step(name, async () => {
          server.mode = 'up';
          await page.goto('/dashboard');
          const token = page.getByLabel('Session token');
          const connect = connectButton(page);
          await expect(token).toBeVisible();
          await expect(page.getByRole('alert')).toHaveCount(0);

          await tabTo(page, token, `${name}: Session token`);
          await page.keyboard.type(TOKEN);
          await tabTo(page, connect, `${name}: Connect`);
          server.mode = mode;
          await page.keyboard.press('Enter');
          if (mode === 'silent') {
            // While it waits: said once, and the button keeps the focus.
            await expect(page.getByText('Connecting to the server.')).toBeAttached();
            await expect(connect).toHaveAttribute('aria-disabled', 'true');
            await expect(connect).toBeFocused();
            await page.clock.fastForward(30_000);
          }

          // The failure is an alert, and the field it is about is described by it.
          const alert = page.getByRole('alert');
          await expect(alert).toHaveText(message);
          await expect(token).toHaveAccessibleName('Session token');
          await expect(token).toHaveAccessibleDescription(message);
          await expect(help(page)).toContainText(guidance);
          await expect(help(page).getByRole('heading', { level: 2, name: 'Troubleshoot locally' })).toBeVisible();
          // The focus is where it was: the next Tab enters the help, Enter tries again.
          await expect(connect).toBeFocused();
          expectVisibleStop(await readFocus(page), `${name}: after the failure`);
          await expectReadable(page, theme, `${name} at ${cell}`);
          await keepPictures(page, testInfo, `${picture}-${width}-${theme}`);

          const copy = help(page).getByRole('button', { name: 'Copy nova doctor --troubleshoot', exact: true });
          await tabTo(page, copy, `${name}: Copy nova doctor --troubleshoot`, { max: 1 });
          await copyTwice(page, copy, 'nova doctor --troubleshoot');

          server.mode = 'up';
          await tabTo(page, connect, `${name}: back to Connect`, { back: true, max: 1 });
          await page.keyboard.press('Enter');
          await expect(nav(page)).toBeVisible();
          await expect(help(page)).toHaveCount(0);
        });
      }
    });

    test(`a failing doctor report, then a healthy one, with the keyboard only: ${cell}`, async ({ page }, testInfo) => {
      await setCell(page, width, theme);
      const server = await mockServer(page);
      await gotoDashboard(page, 'tab=admin');
      const trigger = page.getByRole('button', { name: 'nova doctor', exact: true });
      await expect(trigger).toBeVisible();

      await page.keyboard.press('Tab');
      await page.keyboard.press('Enter'); // the skip link: past the sidebar
      await expect(page.getByRole('main')).toBeFocused();
      await tabTo(page, trigger, 'admin: nova doctor');
      await page.keyboard.press('Enter');

      await expect(help(page).getByRole('heading', { name: 'Troubleshoot locally' })).toBeFocused();
      await expect(help(page)).toContainText('A health check failed or could not complete');
      // The API-key read, which this server does not answer, is an alert of its own.
      await expect(page.getByRole('alert').filter({ hasText: 'overall diagnostic check reported a failure' })).toBeVisible();
      await expect(page.getByText('Diagnostics finished: 1 of 2 checks ok. Failed: opa_binary.')).toBeAttached();
      await keepPictures(page, testInfo, `failed-check-${width}-${theme}`);

      const copy = help(page).getByRole('button', { name: 'Copy nova doctor --troubleshoot', exact: true });
      await tabTo(page, copy, 'help: Copy nova doctor --troubleshoot', { max: 1 });
      await copyTwice(page, copy, 'nova doctor --troubleshoot');
      await page.keyboard.press('Escape');
      await expect(trigger).toBeFocused();

      // A healthy result moves no focus, so it has to be announced where the user is.
      server.doctor = HEALTHY;
      await page.keyboard.press('Enter');
      await expect(page.getByText('Diagnostics finished: 2 of 2 checks ok.')).toBeAttached();
      await expect(help(page)).toHaveCount(0);
      await expect(trigger).toBeFocused();
      expectVisibleStop(await readFocus(page), 'admin: after a healthy result');
    });

    test(`the server stops answering and comes back while the dashboard is open: ${cell}`, async ({ page }) => {
      await setCell(page, width, theme);
      await page.clock.install();
      const server = await mockServer(page);
      await gotoDashboard(page, 'tab=ops');

      // The unhealthy report on this tab: the reason a check failed is readable at every width.
      await expect(help(page)).toContainText('A health check failed or could not complete');
      const why = page.getByRole('main').getByText(WHY);
      await expect(why).toBeVisible();
      expect(await why.evaluate((el) => el.scrollWidth - el.clientWidth), 'the reason is not cut off').toBeLessThanOrEqual(1);

      const connection = page.getByRole('main').getByRole('status').filter({ hasText: /^(connected|server unreachable)$/ });
      await expect(connection).toHaveText('connected');
      server.mode = 'gone';
      await page.clock.fastForward(10_000);
      await expect(connection).toHaveText('server unreachable');

      // The longer state leaves the view's name readable, and does not cover it.
      const title = page.getByRole('heading', { level: 1 });
      expect(await title.evaluate((el) => el.clientWidth > 0 && el.scrollWidth <= el.clientWidth + 1), 'the view name is not cut off').toBe(true);
      const [a, b] = [await title.boundingBox(), await connection.boundingBox()];
      expect(a && b && (a.x + a.width <= b.x || a.y + a.height <= b.y), 'the state does not cover the name').toBe(true);
      const main = page.getByRole('main');
      expect(await main.evaluate((el) => el.scrollWidth - el.clientWidth), 'the view does not scroll sideways').toBeLessThanOrEqual(1);
      await expectReadable(page, theme, `unreachable at ${cell}`);

      // The next question comes at most 20 s after one failure.
      server.mode = 'up';
      await page.clock.fastForward(20_000);
      await expect(connection).toHaveText('connected');
    });
  }
}

test('copying nova support-bundle while disconnected takes only the command and sends nothing', async ({ page }) => {
  await setCell(page, 1440, 'light');
  const server = await mockServer(page);
  server.mode = 'gone';
  await page.goto('/dashboard');
  const field = page.getByLabel('Session token');
  await expect(field).toBeVisible();
  await field.fill(TOKEN);
  await connectButton(page).press('Enter');
  await expect(help(page)).toContainText('The dashboard is not connected');

  const sent: string[] = [];
  page.on('request', (r) => sent.push(`${r.method()} ${r.url()}`));
  const copy = help(page).getByRole('button', { name: 'Copy nova support-bundle', exact: true });
  await tabTo(page, copy, 'help: Copy nova support-bundle');
  await copyTwice(page, copy, 'nova support-bundle');
  expect(sent).toEqual([]);
});

test('reduced motion: the connect screen and its help do not animate', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  const server = await mockServer(page);
  server.mode = 'gone';
  await page.goto('/dashboard');
  await page.getByLabel('Session token').fill(TOKEN);
  await connectButton(page).press('Enter');
  await expect(help(page)).toBeVisible();
  const moving = await page.getByRole('main').evaluate((main) =>
    [main, ...main.querySelectorAll('*')].filter((el) => {
      const s = getComputedStyle(el);
      return [s.transitionDuration, s.animationDuration].some((d) => d.split(',').some((v) => parseFloat(v) >= 0.01));
    }).map((el) => el.tagName));
  expect(moving).toEqual([]);
});
