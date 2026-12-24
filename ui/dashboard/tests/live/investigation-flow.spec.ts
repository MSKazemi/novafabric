/**
 * One investigation from a recorded run to its evidence, against a real `nova serve`: run,
 * recorded event, seal check, recorded replay, comparison with that replay and with another
 * run, and back to the same event.
 *
 * Each step has a spec of its own. This one shows that they hang together on capsules the
 * CLI wrote: two sealed runs of one job whose tool and model answered differently, and a
 * replay of the first. The model is a server on the loopback address, so nothing leaves the
 * machine. The address keeps the run and the event all the way and never a credential or a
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

/** Recorded by both calls, so it must stay in the capsule and never reach an address. */
const VALUES = ['canary-rome-21', 'canary-rome-30'] as const;

// httpx is a dependency of novafabric itself, so the job needs no provider SDK.
const JOB = `import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
from novafabric.capture import record

READING = sys.argv[1]

class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["content-length"]))
        message = {"role": "assistant", "content": "Rome reads " + READING}
        answer = json.dumps({
            "id": "c1", "object": "chat.completion", "model": "model-x",
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 4},
        }).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, *args):
        pass

@record.tool
def lookup(city):
    return {"city": city, "reading": READING}

server = HTTPServer(("127.0.0.1", 0), Model)
threading.Thread(target=server.serve_forever, daemon=True).start()
lookup("Rome")
httpx.post(
    f"http://127.0.0.1:{server.server_address[1]}/v1/chat/completions",
    json={"model": "model-x", "messages": [{"role": "user", "content": "Report the reading."}]},
).raise_for_status()
print("done")
`;

/** Tells the capture that the job's loopback server is a model provider. */
const URL_REGISTRY = `schema_version: "0.1.0"
patterns:
  - match: '^http://127\\.0\\.0\\.1:[0-9]+/v1/'
    match_kind: regex
    gen_ai_system: "local.openai-compatible"
`;

test.describe('live investigation, run to evidence', () => {
  test.skip(reason !== null, reason ?? '');
  test.describe.configure({ mode: 'serial' });

  let server: LiveServer;
  let runs: string[] = [];
  let replayId = '';
  let eventKey = '';
  let modelKey = '';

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
        env.NOVAFABRIC_URL_REGISTRY = join(home, 'url_registry.yaml');
        writeFileSync(env.NOVAFABRIC_URL_REGISTRY, URL_REGISTRY);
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
    const only = (file: string) => {
      const lines = readFileSync(join(server.home, 'capsules', runs[0], file), 'utf8').trim().split('\n');
      expect(lines, file).toHaveLength(1);
      expect(lines[0], 'the capsule holds the value the page must keep out of the address').toContain(VALUES[0]);
      return JSON.parse(lines[0]);
    };
    eventKey = `tool:${only('tool-calls.jsonl').tool_call_id}`;
    modelKey = `model:${only('model-calls.jsonl').model_call_id}`;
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
      await expect(events.getByRole('option', { name: /model-x/ })).toHaveCount(1);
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
      const table = (kind: string) => diff.getByRole('table', { name: new RegExp(`${kind} calls`) });
      const calls = (kind: string) => table(kind).locator('[data-verdict]');
      for (const kind of ['Model', 'Tool']) {
        await expect(calls(kind)).toHaveCount(1);
        await expect(calls(kind)).toHaveAttribute('data-verdict', 'unchanged');
      }

      // Another run whose tool and model gave another answer: changed, and never "no differences".
      await press(page, page.getByRole('button', { name: new RegExp(`^B: use .*${b} as run B$`) }));
      await expect(page.getByLabel('Run B', { exact: true })).toHaveValue(b);
      await press(page, page.locator('form').getByRole('button', { name: 'Diff', exact: true }));
      for (const kind of ['Model', 'Tool']) {
        await expect(calls(kind)).toHaveCount(1);
        await expect(calls(kind)).toHaveAttribute('data-verdict', 'changed');
      }
      await expect(page.getByText(/no differences|identical/i)).toHaveCount(0);

      // The command the page offers says the same, run as shown.
      const command = (await diff.getByRole('button', { name: /^Copy command: nova diff / }).getAttribute('aria-label')) ?? '';
      const cli = nova(server.env, ...command.replace('Copy command: nova ', '').split(' '));
      expect(cli.status, cli.out).toBe(0);
      expect(cli.out).toContain('tool_call changed');
      expect(cli.out).toMatch(/Model calls:\s+~ /);

      // From each changed record to its event, last to the one the investigation started with.
      const modelCall = events.getByRole('option', { name: /model-x/ });
      for (const [kind, key, option] of [['Model', modelKey, modelCall], ['Tool', eventKey, call]] as const) {
        const id = key.slice(key.indexOf(':') + 1);
        await press(page, table(kind).getByRole('link', { name: `${id}: open in the events of run A` }));
        await expect.poll(param(page, 'run')).toBe(a);
        await expect.poll(param(page, 'event')).toBe(key);
        await expect(option).toHaveAttribute('aria-selected', 'true');
        if (key !== eventKey) await page.goBack();
      }

      expect(addresses.length).toBeGreaterThan(5);
      for (const secret of [server.token, ...VALUES]) {
        expect(addresses.filter((url) => url.includes(secret)).length, 'addresses with a credential or a recorded value').toBe(0);
      }
    });
  }
});
