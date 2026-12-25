/**
 * Issue #276: the operator journey from a real alert to its evidence, by keyboard
 * only, against a real `nova serve`, at a desktop and a phone-sized viewport.
 *
 * The alert is not canned: a sealed capsule is captured, one of its sealed files
 * is changed, and `nova verify` raises `ops.seal.verify_failed`, recorded in the
 * audit log the server reads. The journey is alert → triage panel → run → Events →
 * Integrity → Verify, and Back returns to Alerts after each hop.
 *
 * Skipped like the rest of the live suite when no browser or interpreter is
 * available, except under NOVA_E2E_REQUIRED=1 (CI).
 */
import { spawnSync } from 'node:child_process';
import { appendFileSync, readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { test, expect, type Locator, type Page } from '@playwright/test';
import { pythonBin, skipReason, startServer, type LiveServer, seedConnection } from './serve-fixture';

let server: LiveServer;
let runId: string;
const reason = skipReason();
if (reason !== null && process.env.NOVA_E2E_REQUIRED === '1') {
  throw new Error(`live alert journey is required here but cannot run: ${reason}`);
}

/** More than any view here has tab stops; reaching it means the target is not reachable. */
const MAX_TAB_STOPS = 150;

/** Press Tab until `target` has focus, as a keyboard user would. */
async function tabTo(page: Page, target: Locator): Promise<void> {
  await expect(target).toBeVisible();
  for (let i = 0; i < MAX_TAB_STOPS; i++) {
    if (await target.evaluate((el) => el === document.activeElement)) return;
    await page.keyboard.press('Tab');
  }
  throw new Error(`not reachable with ${MAX_TAB_STOPS} Tab presses: ${target}`);
}

/** The page itself must not scroll sideways, and the focused control must be on screen. */
async function expectFitsViewport(page: Page, focused?: Locator): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, 'horizontal page overflow in px').toBeLessThanOrEqual(0);
  if (focused) await expect(focused).toBeInViewport({ ratio: 1 });
}

const param = (page: Page, name: string) => () => new URL(page.url()).searchParams.get(name);

test.describe('live alert → evidence journey', () => {
  test.skip(reason !== null, reason ?? '');
  test.describe.configure({ mode: 'serial' });

  test.beforeAll(async () => {
    server = await startServer(1, { seal: true, alerts: true });
    const capsules = join(server.home, 'capsules');
    const [dir] = readdirSync(capsules);
    const capsule = join(capsules, dir);
    const found = /^run_id:\s*['"]?([^\s'"]+)/m.exec(readFileSync(join(capsule, 'capsule.yaml'), 'utf8'));
    if (!found) throw new Error('seeded capsule.yaml records no run_id');
    runId = found[1];
    appendFileSync(join(capsule, 'trace.jsonl'), '{"tampered": true}\n');
    const verify = spawnSync(pythonBin(), ['-m', 'novafabric.cli.main', 'verify', capsule], {
      env: server.env,
      encoding: 'utf8',
      timeout: 120_000,
    });
    if (verify.status !== 1) {
      throw new Error(`nova verify should fail on the changed capsule (${verify.status}): ${verify.stdout}\n${verify.stderr}`);
    }
  });
  test.afterAll(async () => {
    await server?.stop();
  });

  for (const viewport of [
    { name: 'desktop', width: 1280, height: 800 },
    { name: 'phone', width: 390, height: 844 },
  ]) {
    test(`keyboard only, ${viewport.name} ${viewport.width}px: alert to run, events and evidence, and back`, async ({ page }) => {
      await page.setViewportSize(viewport);
      const writes: string[] = [];
      page.on('request', (r) => {
        const path = new URL(r.url()).pathname;
        if (path.startsWith('/api/') && !['GET', 'HEAD'].includes(r.method())) writes.push(`${r.method()} ${path}`);
      });

      await seedConnection(page, server);
      await page.goto(`${server.base}/dashboard?tab=alerts`);
      const triage = page.getByRole('button', { name: /^Triage alert ops\.seal\.verify_failed about capsule:/ });
      const panel = page.getByRole('dialog', { name: /Triage — ops\.seal\.verify_failed/ });

      /** Alert row → triage panel → one evidence link, keyboard only. */
      const follow = async (linkName: string) => {
        await tabTo(page, triage);
        await expectFitsViewport(page, triage);
        await page.keyboard.press('Enter');
        await expect(panel).toBeVisible();
        const link = panel.getByRole('link', { name: linkName, exact: true });
        await tabTo(page, link);
        await expectFitsViewport(page, link);
        await page.keyboard.press('Enter');
        await expect(panel).toHaveCount(0);
        await expect.poll(param(page, 'tab')).toBe('runs');
        await expect.poll(param(page, 'run')).toBe(runId);
        // The panel is gone; focus must not have fallen back to <body>.
        await expect
          .poll(() => page.evaluate(() => !!document.activeElement?.closest('#main-content')))
          .toBe(true);
      };
      const back = async () => {
        await page.goBack();
        await expect.poll(param(page, 'tab')).toBe('alerts');
        await expect(triage).toBeVisible();
        await expect(panel).toHaveCount(0);
      };

      await follow(`Open in the Run Explorer (not verified): Run ${runId}`);
      await expect(page.getByRole('main').getByText(runId).first()).toBeVisible();
      await expectFitsViewport(page);
      await back();
      // Forward opens the run again, and Back returns once more.
      await page.goForward();
      await expect.poll(param(page, 'run')).toBe(runId);
      await expect(page.getByRole('main').getByText(runId).first()).toBeVisible();
      await back();

      await follow(`Open the run's Events view (no event selected) (not verified): Recorded event`);
      await expect.poll(param(page, 'view')).toBe('events');
      await expectFitsViewport(page);
      await back();

      await follow(`Open the run's Integrity checks (not verified): Evidence (verification) ${runId}`);
      const seal = page.getByRole('region', { name: 'Seal verification' });
      // Nothing is verified until asked.
      await expect(seal).toContainText('Not verified in this session.');
      const verify = seal.getByRole('button', { name: 'Verify seal' });
      await tabTo(page, verify);
      await expectFitsViewport(page, verify);
      await page.keyboard.press('Enter');
      const again = seal.getByRole('button', { name: 'Verify again' });
      await expect(again).toBeFocused();
      await expect(seal.getByTestId('integrity-verdict')).toContainText(/fail/i);
      await expectFitsViewport(page, again);
      await back();

      // The only write in the whole journey is the verify the operator asked for.
      // A stream ticket changes nothing: the Runs view asks for one per visit (four
      // here), and more than that would be a stream that keeps reconnecting.
      const ticket = 'POST /api/stream-ticket';
      // The seeded token is exchanged once, at load, for a cookie session.
      const session = 'POST /api/session';
      expect(writes.filter((w) => w !== ticket && w !== session)).toEqual([`POST /api/runs/${runId}/verify`]);
      expect(writes.filter((w) => w === session).length).toBeLessThanOrEqual(1);
      expect(writes.filter((w) => w === ticket).length).toBeLessThanOrEqual(4);
    });
  }
});
