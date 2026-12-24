/**
 * One investigation from a recorded run to its evidence, against a real `nova serve`: run,
 * recorded event, seal check, recorded replay, comparison with that replay and with another
 * run, and back to the same event.
 *
 * Each step has a spec of its own. This one shows that they hang together on capsules the
 * CLI wrote: two sealed runs of one job whose tool answered differently, and a replay of the
 * first. The address keeps the run and the event all the way and never a credential or a
 * recorded value.
 */
import { spawnSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { delimiter, dirname, isAbsolute, join } from 'node:path';
import { test, expect, type Locator, type Page } from '@playwright/test';
import { pythonBin, seedConnection, skipReason, startServer, type LiveServer } from './serve-fixture';

const reason = skipReason();
if (reason !== null && process.env.NOVA_E2E_REQUIRED === '1') {
  throw new Error(`the live investigation is required here but cannot run: ${reason}`);
}

/** Recorded by the tool, so it must stay in the capsule and never reach an address. */
const VALUES = ['canary-rome-21', 'canary-rome-30'] as const;

const JOB = `import sys
from novafabric.capture import record

@record.tool
def lookup(city):
    return {"city": city, "reading": sys.argv[1]}

lookup("Rome")
print("done")
`;

test.describe('live investigation, run to evidence', () => {
  test.skip(reason !== null, reason ?? '');
  test.describe.configure({ mode: 'serial' });

  let server: LiveServer;
  let runs: string[] = [];
  let replayId = '';
  let eventKey = '';

  const nova = (env: NodeJS.ProcessEnv, ...args: string[]) => {
    const r = spawnSync(pythonBin(), ['-m', 'novafabric.cli.main', ...args], {
      env: { ...env, NO_COLOR: '1', COLUMNS: '240' }, encoding: 'utf8', timeout: 120_000,
    });
    return { status: r.status, out: `${r.stdout ?? ''}\n${r.stderr ?? ''}` };
  };

  test.beforeAll(async () => {
    test.setTimeout(240_000);
    const py = pythonBin();
    // The replay needs an interpreter that has novafabric (see replay-compare.spec.ts).
    const PATH = isAbsolute(py) ? `${dirname(py)}${delimiter}${process.env.PATH ?? ''}` : process.env.PATH ?? '';
    server = await startServer(0, {
      // The tool's value is kept at this level only, and a replay can serve only a kept value.
      env: { PATH, NOVA_CAPTURE_LEVEL: 'forensic' },
      prepare: ({ home, env }) => {
        const ok = (...args: string[]) => {
          const r = nova(env, ...args);
          if (r.status !== 0) throw new Error(`nova ${args[0]} failed: ${r.out}`);
          return r.out;
        };
        const names = (sub: string) => (existsSync(join(home, sub)) ? readdirSync(join(home, sub)) : []);
        const job = join(home, 'agent.py');
        writeFileSync(job, JOB);
        ok('seal', 'init');
        for (const value of VALUES) {
          const before = new Set(names('capsules'));
          ok('capture', '--', py, job, value);
          runs.push(...names('capsules').filter((n) => /^[0-9A-Z]{26}$/.test(n) && !before.has(n)));
        }
        if (runs.length !== 2) throw new Error(`expected two capsules, found ${runs.length}`);
        ok('replay', runs[0]);
        [replayId] = names('replays');
      },
    });
    const call = JSON.parse(readFileSync(join(server.home, 'capsules', runs[0], 'tool-calls.jsonl'), 'utf8').split('\n')[0]);
    expect(JSON.stringify(call), 'the capsule holds the value the page must keep out of the address').toContain(VALUES[0]);
    eventKey = `tool:${call.tool_call_id}`;
  });
  test.afterAll(async () => {
    await server?.stop();
  });

  const param = (page: Page, name: string) => () => new URL(page.url()).searchParams.get(name);
  const press = async (page: Page, target: Locator) => {
    await expect(target).toBeVisible();
    await target.focus();
    await page.keyboard.press('Enter');
  };

  for (const width of [1440, 390]) {
    test(`at ${width}px, with the keyboard`, async ({ page }) => {
      test.setTimeout(150_000);
      await page.setViewportSize({ width, height: 900 });
      const addresses: string[] = [];
      page.on('framenavigated', (f) => { if (f === page.mainFrame()) addresses.push(f.url()); });
      const [a, b] = runs;

      // Run, then the recorded tool call.
      await seedConnection(page, server);
      await page.goto(`${server.base}/dashboard?tab=runs`);
      await press(page, page.locator(`[data-run-row="${a}"]`));
      await expect.poll(param(page, 'run')).toBe(a);
      const views = page.getByRole('tablist', { name: 'Run detail view' });
      const view = async (name: string) => press(page, views.getByRole('tab', { name, exact: true }));
      await view('Events');
      const events = page.getByRole('listbox', { name: 'Run events in recorded order' });
      const call = events.getByRole('option', { name: /lookup/ });
      await expect(call).toHaveCount(1);
      await events.focus();
      await page.keyboard.press('Home');
      for (let i = 0; i < 20 && (await call.getAttribute('aria-selected')) !== 'true'; i++) await page.keyboard.press('ArrowDown');
      await expect.poll(param(page, 'event')).toBe(eventKey);

      // Evidence: checked only when asked, and a self-asserted signer is not called trusted.
      await view('Integrity');
      const seal = page.getByRole('region', { name: 'Seal verification' });
      await expect(seal).toContainText('Not verified in this session.');
      await press(page, seal.getByRole('button', { name: 'Verify seal' }));
      await expect(page.getByTestId('trust-check-signature')).toHaveAttribute('data-status', 'passed');
      await expect(page.getByTestId('trust-check-signer-identity')).not.toHaveAttribute('data-status', 'passed');
      await expect(page.getByText('Every check passed.')).toHaveCount(0);
      expect(param(page, 'run')()).toBe(a);
      expect(param(page, 'event')(), 'the event stays chosen').toBe(eventKey);

      // The recorded replay, and its comparison with the run.
      await view('Replay modes');
      await press(page, page.getByTestId('replay-compare-link'));
      await expect(page.getByLabel('Run A', { exact: true })).toHaveValue(a);
      await expect(page.getByLabel('Run B', { exact: true })).toHaveValue(replayId);
      const diff = page.getByTestId('aligned-diff');
      await expect(diff.locator('[data-verdict]').first()).toHaveAttribute('data-verdict', 'unchanged');

      // Another run whose tool gave another answer: changed, and never "no differences".
      await press(page, page.getByRole('button', { name: new RegExp(`^B: use .*${b} as run B$`) }));
      await expect(page.getByLabel('Run B', { exact: true })).toHaveValue(b);
      await press(page, page.locator('form').getByRole('button', { name: 'Diff', exact: true }));
      const tools = diff.getByRole('table', { name: /Tool calls/ });
      await expect(tools.locator('[data-verdict]')).toHaveCount(1);
      await expect(tools.locator('[data-verdict]')).toHaveAttribute('data-verdict', 'changed');
      await expect(page.getByText(/no differences|identical/i)).toHaveCount(0);

      // The command the page offers says the same, run as shown.
      const command = (await diff.getByRole('button', { name: /^Copy command: nova diff / }).getAttribute('aria-label')) ?? '';
      const cli = nova(server.env, ...command.replace('Copy command: nova ', '').split(' '));
      expect(cli.status, cli.out).toBe(0);
      expect(cli.out).toContain('tool_call changed');

      // From the changed record back to the event the investigation started with.
      await press(page, tools.getByRole('link', { name: `${eventKey.slice('tool:'.length)}: open in the events of run A` }));
      await expect.poll(param(page, 'run')).toBe(a);
      await expect.poll(param(page, 'event')).toBe(eventKey);
      await expect(call).toHaveAttribute('aria-selected', 'true');

      expect(addresses.length).toBeGreaterThan(5);
      for (const secret of [server.token, ...VALUES]) {
        expect(addresses.filter((url) => url.includes(secret)).length, 'addresses with a credential or a recorded value').toBe(0);
      }
    });
  }
});
