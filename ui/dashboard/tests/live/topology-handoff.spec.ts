/**
 * The serve token handed to the topology viewer on ANOTHER origin, with two real
 * `nova serve` processes: A serves the dashboard, B serves `/topology/`.
 *
 * What only a browser can show: the viewer works with a read-only credential the
 * server minted for it (never the dashboard's own token), no token is in a request
 * URL, the viewer asks again after a reload because it keeps the credential in
 * memory only, and a page that is not a dashboard cannot give the viewer a token
 * of its own.
 *
 * B is started with development CORS on (it is off by default), and A must listen where
 * that list lets a dashboard be (127.0.0.1:4321 or :4322).
 * `PW_PORT` picks one of them (default 4322); a port already in use fails the run
 * instead of testing whatever is listening there.
 *
 * Skips and fails under the same rules as serve-smoke.spec.ts.
 */
import { createServer, type Server } from 'node:http';
import { join } from 'node:path';
import { test, expect, type BrowserContext, type Page } from '@playwright/test';
import { skipReason, startServer, type LiveServer } from './serve-fixture';

const DASHBOARD_PORT = Number(process.env.PW_PORT ?? 4322);
const NO_TOKEN_TEXT = /open Topology from the dashboard again/i;

const reason = skipReason();
if (reason !== null && process.env.NOVA_E2E_REQUIRED === '1') {
  throw new Error(`live nova serve smoke is required here but cannot run: ${reason}`);
}

interface Traffic {
  urls: string[];
  /** `Authorization` header and status of every answered request to the viewer's server. */
  answers: { bearer: string; status: number }[];
  /** `Authorization` header of every request sent, answered or not. */
  bearers: string[];
}

/** Record every request URL (pages, popups, WebSockets) and what was sent to `server`. */
function record(context: BrowserContext, server: string): Traffic {
  const seen: Traffic = { urls: [], answers: [], bearers: [] };
  context.on('request', (request) => {
    seen.urls.push(request.url());
    void request.allHeaders().then(
      (h) => h.authorization && seen.bearers.push(h.authorization),
      () => undefined,
    );
  });
  context.on('response', (response) => {
    if (!response.url().startsWith(`${server}/api/`)) return;
    void response.request().allHeaders().then(
      (h) => seen.answers.push({ bearer: h.authorization ?? '', status: response.status() }),
      () => undefined,
    );
  });
  context.on('page', (page) => page.on('websocket', (ws) => seen.urls.push(ws.url())));
  return seen;
}

const stored = (page: Page) =>
  page.evaluate(() => JSON.stringify([{ ...sessionStorage }, { ...localStorage }]));

test.describe('topology viewer token hand-off across origins', () => {
  test.skip(reason !== null, reason ?? '');

  let dashboard: LiveServer | undefined;
  let viewerServer: LiveServer | undefined;

  test.beforeAll(async ({}, testInfo) => {
    if (DASHBOARD_PORT !== 4321 && DASHBOARD_PORT !== 4322) {
      throw new Error(`PW_PORT must be 4321 or 4322 (nova serve's development CORS list), not ${DASHBOARD_PORT}`);
    }
    const log = (name: string) => join(testInfo.project.outputDir, `nova-serve-${name}.log`);
    dashboard = await startServer(0, { port: DASHBOARD_PORT, logFile: log('dashboard') });
    viewerServer = await startServer(1, {
      serveArgs: ['--topology'],
      env: { NOVAFABRIC_SERVE_DEV_CORS: '1' },
      logFile: log('viewer'),
    });
  });
  test.afterAll(async () => {
    await viewerServer?.stop();
    await dashboard?.stop();
  });

  test('the viewer gets a read-only credential by message, again after a reload, and no token is in a URL', async ({ context, page }) => {
    const a = dashboard!;
    const b = viewerServer!;
    const seen = record(context, b.base);
    // The dashboard on A is connected to B, as after its connect screen.
    await context.addInitScript(
      ({ origin, token, base }) => {
        if (window.location.origin !== origin) return;
        localStorage.setItem('novafabric.serve-token', token);
        localStorage.setItem('novafabric.serve-base', base);
      },
      { origin: a.base, token: b.token, base: b.base },
    );
    // The viewer's requests: answered 200 under a bearer that is not the dashboard's own token.
    const viewerBearer = (x: { bearer: string; status: number }) =>
      x.status === 200 && x.bearer.startsWith('Bearer ') && x.bearer !== `Bearer ${b.token}`;
    const accepted = () => seen.answers.filter(viewerBearer).length;

    await page.goto(`${a.base}/dashboard`);
    const button = page.getByRole('button', { name: /^Topology/ });
    await expect(button).toBeVisible();
    const before = accepted();
    const [viewer] = await Promise.all([page.waitForEvent('popup'), button.click()]);
    await viewer.waitForURL(`${b.base}/topology/`);
    await expect.poll(accepted).toBeGreaterThan(before);
    await expect(viewer.getByText(NO_TOKEN_TEXT)).toHaveCount(0);
    // Held in memory only: nothing for a later page on that origin to read.
    expect(await stored(viewer)).not.toContain(b.token);

    const beforeReload = seen.answers.length;
    await viewer.reload();
    await expect
      .poll(() => seen.answers.slice(beforeReload).filter(viewerBearer).length)
      .toBeGreaterThan(0);
    await expect(viewer.getByText(NO_TOKEN_TEXT)).toHaveCount(0);
    expect(await stored(viewer)).not.toContain(b.token);

    // With the dashboard gone there is nobody to ask: say what to do.
    await page.close();
    await viewer.reload();
    await expect(viewer.getByText(NO_TOKEN_TEXT)).toBeVisible();

    expect(seen.urls.some((u) => u.startsWith(`${b.base}/topology/`))).toBe(true);
    for (const secret of [b.token, encodeURIComponent(b.token), a.token, encodeURIComponent(a.token)]) {
      expect(seen.urls.filter((u) => u.includes(secret)).length).toBe(0);
    }
  });

  test('a page that is not a dashboard cannot give the viewer its own token', async ({ context, page }) => {
    const b = viewerServer!;
    const seen = record(context, b.base);
    // Another origin that opens the viewer and keeps offering it a token.
    const hostile: Server = createServer((_req, res) => {
      res.writeHead(200, { 'content-type': 'text/html' });
      res.end(`<!doctype html><button id="go">open</button><script>
        document.getElementById('go').onclick = () => {
          const viewer = window.open(${JSON.stringify(`${b.base}/topology/`)});
          setInterval(() => viewer.postMessage(
            { type: 'novafabric:topology-token', token: 'planted-token' },
            ${JSON.stringify(b.base)}), 50);
        };
      </script>`);
    });
    await new Promise<void>((done) => hostile.listen(0, '127.0.0.1', done));
    try {
      const address = hostile.address();
      const port = typeof address === 'object' && address ? address.port : 0;
      await page.goto(`http://127.0.0.1:${port}/`);
      const [viewer] = await Promise.all([page.waitForEvent('popup'), page.click('#go')]);
      // An absence needs a wait: longer than the viewer waits for its opener (3 s).
      await viewer.waitForTimeout(5_000);
      expect(seen.bearers).not.toContain('Bearer planted-token');
      expect(await stored(viewer)).not.toContain('planted-token');
      await expect(viewer.getByText(NO_TOKEN_TEXT)).toBeVisible();
    } finally {
      hostile.closeAllConnections();
      await new Promise<void>((done) => hostile.close(() => done()));
    }
  });
});
