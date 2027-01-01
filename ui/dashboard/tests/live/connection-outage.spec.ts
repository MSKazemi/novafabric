/**
 * Connecting, a wrong token, and a server that goes away and comes back, against a
 * real `nova serve`, with the keyboard only.
 *
 * What a mocked server cannot show: that a stopped process is reported as unreachable,
 * that the same page finds it again on the same address, and what is left of the
 * sign-in then. A restarted server keeps its token (the `.serve-token` file) but not
 * its browser sessions, so the page asks for the token once more and says why.
 * Either the health poll or the Admin view's own 30 s read reaches the restarted server
 * first. Both are right and end differently, so each has a test that holds the other back.
 *
 * Skips and fails under the same rules as serve-smoke.spec.ts.
 */
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test, expect, type Page } from '@playwright/test';
import { expectVisibleStop, readFocus, tabTo } from '../e2e/fixtures/keyboard';
import { keepPictures } from '../e2e/fixtures/pictures';
import { offlineCliEnv, pythonBin, skipReason, startServer, type LiveServer } from './serve-fixture';

let server: LiveServer;
const reason = skipReason();
if (reason !== null && process.env.NOVA_E2E_REQUIRED === '1') {
  throw new Error(`live nova serve smoke is required here but cannot run: ${reason}`);
}

const help = (page: Page) => page.getByRole('region', { name: 'Local troubleshooting' });
const connectButton = (page: Page) => page.getByRole('button', { name: /^Connect/ });
const connection = (page: Page) =>
  page.getByRole('main').getByRole('status').filter({ hasText: /^(connected|server unreachable)$/ });
const sessionExpired = (page: Page) => page.getByRole('alert').filter({ hasText: 'Session expired' });
/** What the Admin view reads again every 30 s, with the session. */
const ADMIN_READS = '**/api/admin/**';
const HEALTH_POLL = '**/api/health';

/** Type `token` into the connect form that is on screen, and submit it from the button. `again`: from there. */
async function connectWith(page: Page, token: string, { again = false } = {}): Promise<void> {
  const field = page.getByLabel('Session token');
  await expect(field).toBeVisible();
  await tabTo(page, field, 'connect: Session token', { back: again });
  await page.keyboard.press('ControlOrMeta+a');
  await page.keyboard.type(token);
  await tabTo(page, connectButton(page), 'connect: Connect');
  await page.keyboard.press('Enter');
}

/** The token is in no place that outlives the page or is written to a log. */
async function expectTokenNotKept(page: Page, token: string): Promise<void> {
  expect(page.url()).not.toContain(token);
  const stored = await page.evaluate(() => JSON.stringify([{ ...localStorage }, { ...sessionStorage }]));
  expect(stored.includes(token), 'the token is in browser storage').toBe(false);
}

/**
 * Press "Copy nova support-bundle" with the keyboard and return what the browser's own
 * clipboard then holds, with every request the page sent meanwhile.
 */
async function copySupportCommand(page: Page): Promise<{ command: string; sent: string[] }> {
  const sent: string[] = [];
  const record = (r: { method: () => string; url: () => string }) => sent.push(`${r.method()} ${r.url()}`);
  page.on('request', record);
  const copy = help(page).getByRole('button', { name: 'Copy nova support-bundle', exact: true });
  await tabTo(page, copy, 'help: Copy nova support-bundle');
  await page.keyboard.press('Enter');
  await expect(help(page).getByRole('status')).toHaveText('nova support-bundle copied.');
  page.off('request', record);
  return { command: await page.evaluate(() => navigator.clipboard.readText()), sent };
}

test.describe('connection to a live nova serve', () => {
  test.skip(reason !== null, reason ?? '');
  test.describe.configure({ mode: 'serial' });

  test.beforeAll(async ({}, testInfo) => {
    test.setTimeout(240_000);
    server = await startServer(1, { logFile: join(testInfo.project.outputDir, 'nova-serve-outage.log') });
  });
  test.afterAll(async () => {
    await server?.stop();
  });

  test('a wrong token is refused with its reason, and the right one connects', async ({ page }, testInfo) => {
    await page.goto(`${server.base}/dashboard`);
    await connectWith(page, 'not-the-token');
    await expect(page.getByRole('alert')).toContainText('token rejected');
    await expect(help(page)).toContainText('did not accept this session token');
    await expect(connectButton(page)).toBeFocused();
    await keepPictures(page, testInfo, 'live-denied-401', server.token);

    await connectWith(page, server.token, { again: true });
    await expect(connection(page)).toHaveText('connected');
    await expect(help(page)).toHaveCount(0);
    await expectTokenNotKept(page, server.token);
  });

  test('the doctor report on screen is the one the server gave', async ({ page }, testInfo) => {
    await page.goto(`${server.base}/dashboard?tab=admin`);
    await connectWith(page, server.token);
    const trigger = page.getByRole('button', { name: 'nova doctor', exact: true });
    await expect(trigger).toBeVisible();
    await tabTo(page, trigger, 'admin: nova doctor');
    const answer = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/doctor');
    await page.keyboard.press('Enter');
    const report = (await (await answer).json()) as { checks: Array<{ name: string; ok: boolean }> };

    // A throwaway home has no seal log and no knowledge graph: the report has failures.
    // `cap003_gdpr_legal_review` only states a posture: the announcement does not count it.
    const judged = report.checks.filter((c) => c.name !== 'cap003_gdpr_legal_review');
    const failed = judged.filter((c) => !c.ok).map((c) => c.name);
    expect(failed.length).toBeGreaterThan(0);
    await expect(page.getByText(
      `Diagnostics finished: ${judged.length - failed.length} of ${judged.length} checks ok. Failed: ${failed.join(', ')}.`,
    )).toBeAttached();
    for (const name of failed) {
      await expect(page.getByRole('row', { name: new RegExp(`^${name} fail`) })).toBeVisible();
    }
    await expect(help(page).getByRole('heading', { name: 'Troubleshoot locally' })).toBeFocused();
    await expect(help(page)).toContainText('A health check failed or could not complete');
    await keepPictures(page, testInfo, 'live-failed-check', server.token);
    await page.keyboard.press('Escape');
    await expect(trigger).toBeFocused();
  });

  test('the server goes away and comes back while the dashboard is open', async ({ page }, testInfo) => {
    test.setTimeout(300_000);
    await page.goto(`${server.base}/dashboard?tab=admin`);
    await connectWith(page, server.token);
    await expect(connection(page)).toHaveText('connected');
    const trigger = page.getByRole('button', { name: 'nova doctor', exact: true });
    await expect(trigger).toBeVisible();

    await server.halt();
    // Asked every 10 s; nobody has to press anything to learn it.
    await expect(connection(page)).toHaveText('server unreachable', { timeout: 30_000 });
    await tabTo(page, trigger, 'admin: nova doctor');
    await page.keyboard.press('Enter');
    await expect(help(page)).toContainText('A health check failed or could not complete');
    await expect(trigger).toBeVisible(); // the view stays: an outage is not a sign-out
    await keepPictures(page, testInfo, 'live-server-gone', server.token);

    // Held until the sign-in is over: refused by the new process, they would end it earlier.
    await page.route(ADMIN_READS, (route) => route.abort('connectionrefused'));
    await server.resume();
    // Asked less often while it fails, so this takes longer than the first notice.
    await expect(connection(page)).toHaveText('connected', { timeout: 120_000 });

    // The sessions ended with the old process: the next read says so and asks for the token.
    await page.keyboard.press('Escape');
    await expect(trigger).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(sessionExpired(page)).toBeVisible();
    await expect(help(page)).toContainText('did not accept this session token');
    await page.unroute(ADMIN_READS);
    await connectWith(page, server.token);
    await expect(connection(page)).toHaveText('connected');
    await expectTokenNotKept(page, server.token);
  });

  test('a background read that meets the restarted server first ends the sign-in and says why', async ({ page }) => {
    test.setTimeout(300_000);
    await page.goto(`${server.base}/dashboard?tab=admin`);
    await connectWith(page, server.token);
    await expect(connection(page)).toHaveText('connected');
    await expect(page.getByRole('button', { name: 'nova doctor', exact: true })).toBeVisible();

    await server.halt();
    await expect(connection(page)).toHaveText('server unreachable', { timeout: 30_000 });
    await page.route(HEALTH_POLL, (route) => route.abort('connectionrefused'));
    await server.resume();
    // Nobody presses anything: the next 30 s read is refused, and "server unreachable" must not stay.
    await expect(sessionExpired(page)).toBeVisible({ timeout: 45_000 });
    await expect(connection(page)).toHaveCount(0);
    await expect(help(page)).toContainText('did not accept this session token');

    await page.unroute(HEALTH_POLL);
    await connectWith(page, server.token);
    await expect(connection(page)).toHaveText('connected');
    await expectTokenNotKept(page, server.token);
  });

  test('a connect while the server is down fails with its reason, and Enter retries it', async ({ page }, testInfo) => {
    test.setTimeout(240_000);
    await page.goto(`${server.base}/dashboard`);
    await expect(page.getByLabel('Session token')).toBeVisible();
    await server.halt();
    await connectWith(page, server.token);
    await expect(page.getByRole('alert')).toContainText('Could not connect');
    await expect(help(page)).toContainText('The dashboard is not connected');
    await expect(connectButton(page)).toBeFocused();
    expectVisibleStop(await readFocus(page), 'connect: after the failure');
    await keepPictures(page, testInfo, 'live-disconnected', server.token);

    await server.resume();
    await page.keyboard.press('Enter');
    await expect(connection(page)).toHaveText('connected');
    await expect(help(page)).toHaveCount(0);
  });

  test('the copied support-bundle command runs, and copying it sends nothing', async ({ page, context }) => {
    test.setTimeout(300_000);
    await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: server.base });
    await page.goto(`${server.base}/dashboard?tab=ops`);
    await expect(page.getByLabel('Session token')).toBeVisible();

    await server.halt();
    await connectWith(page, server.token);
    await expect(help(page)).toContainText('The dashboard is not connected');
    const offline = await copySupportCommand(page);
    expect(offline).toEqual({ command: 'nova support-bundle', sent: [] });

    await server.resume();
    await connectWith(page, server.token, { again: true });
    await expect(connection(page)).toHaveText('connected');
    // A throwaway home has failed checks, so the Ops tab offers the handoff too.
    await expect(help(page)).toContainText('A health check failed or could not complete');
    const online = await copySupportCommand(page);
    expect(online.command).toBe('nova support-bundle');
    // The tab keeps reading in the background; copying must add no write and no upload.
    expect(online.sent.filter((r) => !r.startsWith('GET ') || r.includes('support'))).toEqual([]);

    // Run what was copied, as the user would: on the server's store, from an empty
    // directory, with no configuration from this machine.
    const root = mkdtempSync(join(tmpdir(), 'nova-support-e2e-'));
    try {
      const run = spawnSync(pythonBin(), ['-m', 'novafabric.cli.main', ...offline.command.split(' ').slice(1)], {
        cwd: root,
        env: { ...offlineCliEnv(root), NOVAFABRIC_HOME: server.home },
        encoding: 'utf8',
        timeout: 180_000,
      });
      expect(run.status, `${run.stdout}\n${run.stderr}`).toBe(0);
      const archives = readdirSync(root).filter((n) => /^nova-support-bundle-.*\.tar\.gz$/.test(n));
      expect(archives).toHaveLength(1);
      const text = spawnSync('tar', ['-xzOf', join(root, archives[0])], { encoding: 'utf8' });
      expect(text.status, text.stderr).toBe(0);
      expect(text.stdout.length).toBeGreaterThan(0);
      expect(text.stdout.includes(server.token), 'the session token is in the archive').toBe(false);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});
