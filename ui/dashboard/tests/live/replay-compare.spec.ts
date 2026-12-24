/**
 * From a recorded replay to the comparison of the run and that replay, against a real
 * `nova serve` and a real `nova replay` (issue #269).
 *
 * What a mocked spec cannot show: `nova replay` writes outside the capsule store, so the
 * link is only useful when the server finds the replay there, and the command it prints
 * must work as typed.
 */
import { spawnSync } from 'node:child_process';
import { readdirSync, renameSync } from 'node:fs';
import { delimiter, dirname, isAbsolute, join } from 'node:path';
import { test, expect, type Page } from '@playwright/test';
import { pythonBin, seedConnection, skipReason, startServer, type LiveServer } from './serve-fixture';

const reason = skipReason();
if (reason !== null && process.env.NOVA_E2E_REQUIRED === '1') {
  throw new Error(`the live replay comparison is required here but cannot run: ${reason}`);
}

test.describe('live comparison of a run and its replay', () => {
  test.skip(reason !== null, reason ?? '');
  test.describe.configure({ mode: 'serial' });

  let server: LiveServer;
  let runId = '';
  let replayId = '';
  let printed = '';

  const nova = (args: string[]) => spawnSync(pythonBin(), ['-m', 'novafabric.cli.main', ...args], {
    env: server.env, encoding: 'utf8', timeout: 120_000,
  });
  const replayDirs = () => readdirSync(join(server.home, 'replays'));

  test.beforeAll(async () => {
    // The seeded job runs `python3`. Its replay needs an interpreter that has novafabric,
    // or the replay dispatcher cannot be installed and the replay rightly fails.
    const py = pythonBin();
    const PATH = isAbsolute(py) ? `${dirname(py)}${delimiter}${process.env.PATH ?? ''}` : process.env.PATH ?? '';
    server = await startServer(1, { env: { PATH } });
    [runId] = readdirSync(join(server.home, 'capsules')).filter((name) => /^[0-9A-Z]{26}$/.test(name));
    const forensic = nova(['replay', runId, '--mode', 'forensic']);
    expect(forensic.status, forensic.stderr).toBe(0);
    const before = new Set(replayDirs());
    const mocked = nova(['replay', runId]);
    expect(mocked.status, mocked.stdout + mocked.stderr).toBe(0);
    [replayId] = replayDirs().filter((name) => !before.has(name));
    printed = mocked.stdout;
  });
  test.afterAll(async () => {
    await server?.stop();
  });

  const openWorkspace = async (page: Page) => {
    await seedConnection(page, server);
    await page.goto(`${server.base}/dashboard?tab=runs&run=${runId}&view=replay-modes`);
    await expect(page.getByRole('list', { name: 'Recorded replays' })).toBeVisible();
  };
  const link = (page: Page) => page.getByTestId('replay-compare-link');
  const expectComparison = async (page: Page) => {
    await expect(page.getByLabel('Run A', { exact: true })).toHaveValue(runId);
    await expect(page.getByLabel('Run B', { exact: true })).toHaveValue(replayId);
    await expect(page.getByRole('heading', { name: 'Aligned comparison' })).toBeVisible();
  };

  test('the command `nova replay` prints works as typed', () => {
    const command = /recorded run: nova (diff .*)$/m.exec(printed)?.[1] ?? '';
    expect(command).toContain(replayId);
    const diff = nova(command.split(' '));
    expect(diff.status, diff.stdout + diff.stderr).toBe(0);
  });

  test('keyboard: the link opens the comparison, and Back returns to that replay', async ({ page }) => {
    await openWorkspace(page);
    await expect(link(page)).toHaveCount(1);
    const url = new URL((await link(page).getAttribute('href')) ?? '', server.base);
    expect(Object.fromEntries(url.searchParams)).toEqual({ tab: 'diff', run_a: runId, run_b: replayId });

    await link(page).focus();
    await page.keyboard.press('Enter');
    await expectComparison(page);
    expect(page.url()).not.toContain(server.token);

    await page.goBack();
    await expect(link(page)).toBeVisible();
    await expect(page).toHaveURL(/view=replay-modes/);
  });

  test('the link opens in a new tab', async ({ page, context }) => {
    await openWorkspace(page);
    const opened = context.waitForEvent('page');
    await link(page).click({ modifiers: ['ControlOrMeta'] });
    const tab = await opened;
    await expectComparison(tab);
    expect(tab.url()).not.toContain(server.token);
  });

  test('a replay that ran nothing says why there is no comparison', async ({ page }) => {
    await openWorkspace(page);
    await page.locator('summary', { hasText: 'forensic' }).click();
    await expect(page.getByTestId('replay-compare-reason'))
      .toHaveText('No comparison to open: a forensic replay does not run the command again, so there is no replay to compare.');
  });

  test('an old link says so when the recorded run is gone', async ({ page }) => {
    const capsule = join(server.home, 'capsules', runId);
    renameSync(capsule, join(server.home, 'gone'));
    try {
      await seedConnection(page, server);
      await page.goto(`${server.base}/dashboard?tab=diff&run_a=${runId}&run_b=${replayId}`);
      await expect(page.getByText(/a run in this comparison is not in the store/).first()).toBeVisible();
      await expect(page.getByText(new RegExp(`run not found: ${runId}`)).first()).toBeVisible();
    } finally {
      renameSync(join(server.home, 'gone'), capsule);
    }
  });
});
