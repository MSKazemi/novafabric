/**
 * Disconnect leaves no run data in the browser's HTTP cache.
 *
 * Polled reads carry `Cache-Control: private, max-age=…`, so the browser keeps them.
 * Removing the session and the page key does not remove those copies; the server's
 * answer to the sign-out has to ask the browser to (`Clear-Site-Data`). Only a real
 * browser can show that: `cache: 'only-if-cached'` reads what it kept and never asks
 * the server. One case takes the header out on the way, so that the check is known to
 * see a kept copy.
 *
 * The same answer removes the session cookie, and a browser may hold it back. A sign-in
 * made meanwhile would lose its cookie when it arrives, so the dashboard's next sign-in
 * in that page waits for it, for a few seconds at most.
 *
 * Every browser starts from a profile folder, so the cache is the on-disk one. That
 * matters for the last case: a browser may hold the answer back while it empties a
 * large disk cache. Firefox runs when Playwright's Firefox is installed.
 */
import { existsSync, mkdtempSync, readdirSync, rmSync, statSync } from 'node:fs';
import { createServer, request as forward, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { chromium, firefox, test, expect, type BrowserType, type Page } from '@playwright/test';
import { seedConnection, skipReason, startServer, type LiveServer } from './serve-fixture';

// Traces would hold every body of the large-cache case.
test.use({ trace: 'off' });

/** A read the dashboard itself does not make, so nothing puts it back after sign-out. */
const READ = '/api/runs?limit=7';
/** How long the slow proxy holds the sign-out answer back: longer than a sign-in waits, */
const HOLD_MS = 12_000;
/** and shorter. */
const SHORT_HOLD_MS = 3_000;
/** The longest a sign-in waits for a sign-out (`SIGN_OUT_WAIT_MS` in browserSession.ts). */
const SIGN_IN_WAITS_MS = 5_000;
/** Entries of 32 KiB that the large-cache case stores first: about 128 MiB. */
const FILL_ENTRIES = 4_000;

async function listen(server: Server): Promise<{ port: number; close: () => void }> {
  await new Promise<void>((done) => server.listen(0, '127.0.0.1', done));
  return {
    port: (server.address() as AddressInfo).port,
    close: () => {
      server.closeAllConnections();
      server.close();
    },
  };
}

/** Another web application on this machine: cacheable answers, none of them Nova's. */
function neighbour() {
  const block = Buffer.alloc(32 * 1024, 'x');
  return listen(
    createServer((req, res) => {
      if (req.url === '/') {
        res.writeHead(200, { 'content-type': 'text/html' });
        res.end('<!doctype html><title>neighbour</title>');
        return;
      }
      res.writeHead(200, {
        'content-type': 'application/octet-stream',
        'cache-control': 'private, max-age=600',
      });
      res.end(req.url?.startsWith('/fill/') ? block : 'kept');
    }),
  );
}

/** `base` behind a proxy that can drop `Clear-Site-Data` or hold a sign-out answer back. */
async function proxyTo(base: string, change: { drop?: boolean; holdSignOutMs?: number }) {
  const target = new URL(base);
  const proxy = await listen(
    createServer((req, res) => {
      const up = forward(
        {
          host: target.hostname,
          port: target.port,
          path: req.url,
          method: req.method,
          headers: req.headers,
          agent: false,
        },
        (answer) => {
          const headers = { ...answer.headers };
          if (change.drop) delete headers['clear-site-data'];
          const send = () => {
            if (res.destroyed) return;
            res.writeHead(answer.statusCode ?? 502, headers);
            answer.pipe(res);
          };
          if (req.method === 'DELETE' && change.holdSignOutMs) {
            setTimeout(send, change.holdSignOutMs);
          } else {
            send();
          }
        },
      );
      up.on('error', () => res.destroy());
      res.on('close', () => up.destroy());
      req.pipe(up);
    }),
  );
  return { base: `http://127.0.0.1:${proxy.port}`, close: proxy.close };
}

/** Whether the browser still holds an answer to `path`; nothing is asked of the server. */
function kept(page: Page, path: string, headers: Record<string, string> = {}): Promise<boolean> {
  return page.evaluate(
    async ([url, sent]) => {
      try {
        const res = await fetch(url, { headers: sent, mode: 'same-origin', cache: 'only-if-cached' });
        return res.ok;
      } catch {
        return false; // not in the cache
      }
    },
    [path, headers] as const,
  );
}

const keptRead = (page: Page, key: string) => kept(page, READ, { 'X-Nova-Session': key });

/** Open the dashboard at `base`, signed in, and make one read that the browser keeps. */
async function signInAndRead(page: Page, server: LiveServer, base: string): Promise<string> {
  await seedConnection(page, { ...server, base });
  await page.goto(`${base}/dashboard`);
  await expect(page.getByText('total runs')).toBeVisible();
  const stored = () => page.evaluate(() => localStorage.getItem('novafabric.serve-token') ?? '');
  await expect.poll(stored).toMatch(/^@cookie:/);
  const key = (await stored()).slice('@cookie:'.length);
  await read(page, key);
  return key;
}

async function read(page: Page, key: string): Promise<void> {
  await page.evaluate(
    async ([path, pageKey]) => {
      await (await fetch(path, { headers: { 'X-Nova-Session': pageKey } })).text();
    },
    [READ, key] as const,
  );
  expect(await keptRead(page, key), 'the browser keeps this read while signed in').toBe(true);
}

/** Press Disconnect; the returned promise is the server's answer and how long it took. */
async function pressDisconnect(page: Page) {
  const pressed = Date.now();
  const answered = page
    .waitForResponse(
      (r) => r.request().method() === 'DELETE' && r.url().endsWith('/api/session'),
      { timeout: 60_000 },
    )
    .then((response) => ({ response, ms: Date.now() - pressed }));
  // Not `finished()`: the dashboard does not read this body, so the browser may never
  // report the response as finished.
  await page.getByRole('button', { name: /disconnect/i }).click();
  return { pressed, answered };
}

const signInScreen = (page: Page) =>
  page.getByRole('heading', { level: 1, name: /Connect to\s+nova serve/ });

/** Sign in again on the sign-in screen. */
async function connect(page: Page, token: string): Promise<void> {
  await page.getByLabel('Session token').fill(token);
  await page.getByRole('button', { name: 'Connect →' }).click();
}

/** A sign-in that does not go through the dashboard, so it waits for nothing. */
function signInDirectly(page: Page, token: string): Promise<{ status: number; key: string }> {
  return page.evaluate(async (bearer) => {
    const res = await fetch('/api/session', {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${bearer}`,
        'X-Nova-Session': 'new',
        'content-type': 'application/json',
      },
      body: '{}',
    });
    const { page_key: key } = (await res.json()) as { page_key: string };
    return { status: res.status, key };
  }, token);
}

/** The status of a read made with the page key `key`, or with the stored one. */
function readStatus(page: Page, key?: string): Promise<number> {
  return page.evaluate(async (given) => {
    const stored = localStorage.getItem('novafabric.serve-token') ?? '';
    const res = await fetch('/api/runs?limit=1', {
      headers: { 'X-Nova-Session': given ?? stored.slice('@cookie:'.length) },
      cache: 'no-store',
    });
    return res.status;
  }, key);
}

/** The order in which the browser got the sign-out answered and sent the next sign-in. */
function watchSessionCalls(page: Page): string[] {
  const seen: string[] = [];
  const session = (url: string) => url.endsWith('/api/session');
  page.on('request', (r) => {
    if (session(r.url()) && r.method() === 'POST') seen.push('sign-in sent');
  });
  page.on('response', (r) => {
    if (!session(r.url())) return;
    if (r.request().method() === 'DELETE') seen.push('sign-out answered');
    else seen.push(`sign-in answered ${r.status()}`);
  });
  return seen;
}

/** A browser over an empty profile folder, so that its cache is on disk. */
async function openBrowser(engine: BrowserType) {
  const profile = mkdtempSync(join(tmpdir(), 'nova-sign-out-'));
  const context = await engine.launchPersistentContext(
    profile,
    engine === chromium
      ? { channel: process.env.PW_CHANNEL || 'chromium' }
      : { firefoxUserPrefs: { 'browser.cache.disk.enable': true } },
  );
  return {
    context,
    profile,
    page: context.pages()[0] ?? (await context.newPage()),
    close: async () => {
      await context.close();
      rmSync(profile, { recursive: true, force: true });
    },
  };
}

function megabytes(folder: string): number {
  let bytes = 0;
  for (const name of readdirSync(folder, { recursive: true }) as string[]) {
    try {
      const entry = statSync(join(folder, name));
      if (entry.isFile()) bytes += entry.size;
    } catch {
      // The browser removed it meanwhile.
    }
  }
  return Math.round(bytes / 1024 / 1024);
}

let server: LiveServer;
let other: Awaited<ReturnType<typeof neighbour>>;
const reason = skipReason();
if (reason !== null && process.env.NOVA_E2E_REQUIRED === '1') {
  throw new Error(`the live sign-out cache check is required here but cannot run: ${reason}`);
}

test.beforeAll(async () => {
  if (reason !== null) return;
  server = await startServer(1);
  other = await neighbour();
});
test.afterAll(async () => {
  other?.close();
  await server?.stop();
});

for (const engine of [chromium, firefox]) {
  const name = engine.name();
  const installed =
    Boolean(engine === chromium && process.env.PW_CHANNEL) || existsSync(engine.executablePath());

  /** Printed, and attached to the report: what this browser did. */
  const measured = (what: string, value: unknown) => {
    const line = `[${name}] ${what}: ${String(value)}`;
    console.log(line);
    test.info().annotations.push({ type: 'measured', description: line });
  };

  test.describe(`sign-out and the browser cache (${name})`, () => {
    test.skip(reason !== null, reason ?? '');
    test.skip(!installed, `Playwright's ${name} is not installed`);

    test('Disconnect removes the kept reads and leaves other data', async () => {
      const browser = await openBrowser(engine);
      try {
        const { page, context } = browser;
        const key = await signInAndRead(page, server, server.base);
        await page.evaluate(() => {
          localStorage.setItem('e2e-marker', '1');
          document.cookie = 'e2e-marker=1; path=/; SameSite=Strict';
        });
        // The same site on another port, and another site: each keeps one answer.
        const neighbours: Page[] = [];
        for (const host of ['127.0.0.1', 'localhost']) {
          const tab = await context.newPage();
          await tab.goto(`http://${host}:${other.port}/`);
          await tab.evaluate(async () => (await fetch('/kept')).text());
          expect(await kept(tab, '/kept'), `${host} keeps its answer`).toBe(true);
          neighbours.push(tab);
        }
        await page.bringToFront();

        const { answered } = await pressDisconnect(page);
        const { response } = await answered;
        expect(response.ok()).toBe(true);
        // Not `headers()`: in Chromium it did not list this header.
        expect(await response.headerValue('clear-site-data')).toBe('"cache"');
        await expect.poll(() => keptRead(page, key)).toBe(false);

        // Only the cache: this origin's storage and cookies are as they were.
        expect(await page.evaluate(() => localStorage.getItem('e2e-marker'))).toBe('1');
        expect(await page.evaluate(() => document.cookie)).toContain('e2e-marker=1');
        measured('same host, other port: still cached', await kept(neighbours[0], '/kept'));
        const elsewhere = await kept(neighbours[1], '/kept');
        measured('other site: still cached', elsewhere);
        expect.soft(elsewhere, 'another site keeps its cache').toBe(true);
      } finally {
        await browser.close();
      }
    });

    test('without the header the read stays, so the check above can fail', async () => {
      const proxy = await proxyTo(server.base, { drop: true });
      const browser = await openBrowser(engine);
      try {
        const { page } = browser;
        const key = await signInAndRead(page, server, proxy.base);
        const { answered } = await pressDisconnect(page);
        expect((await answered).response.ok()).toBe(true);
        await expect(signInScreen(page)).toBeVisible();
        expect(await keptRead(page, key)).toBe(true);
      } finally {
        await browser.close();
        proxy.close();
      }
    });

    test('Disconnect does not wait for the answer', async () => {
      const proxy = await proxyTo(server.base, { holdSignOutMs: HOLD_MS });
      const browser = await openBrowser(engine);
      try {
        const { page } = browser;
        await signInAndRead(page, server, proxy.base);
        const { answered } = await pressDisconnect(page);
        let done = false;
        void answered.then(() => (done = true));
        await expect(signInScreen(page)).toBeVisible({ timeout: HOLD_MS / 2 });
        expect(await page.evaluate(async () => (await fetch('/api/health')).ok)).toBe(true);
        expect(done, 'the screen changed before the sign-out was answered').toBe(false);
        await answered;
      } finally {
        await browser.close();
        proxy.close();
      }
    });

    test('a sign-in that does not wait for the sign-out loses its session', async () => {
      const proxy = await proxyTo(server.base, { holdSignOutMs: SHORT_HOLD_MS });
      const browser = await openBrowser(engine);
      try {
        const { page } = browser;
        await signInAndRead(page, server, proxy.base);
        const { answered } = await pressDisconnect(page);
        await expect(signInScreen(page)).toBeVisible();
        const signedIn = await signInDirectly(page, server.token);
        expect(signedIn.status).toBe(200);
        await answered;
        expect(await readStatus(page, signedIn.key)).toBe(401);
      } finally {
        await browser.close();
        proxy.close();
      }
    });

    test('a sign-in right after Disconnect waits for the sign-out, and stays', async () => {
      const proxy = await proxyTo(server.base, { holdSignOutMs: SHORT_HOLD_MS });
      const browser = await openBrowser(engine);
      try {
        const { page } = browser;
        await signInAndRead(page, server, proxy.base);
        const calls = watchSessionCalls(page);
        const { answered } = await pressDisconnect(page);
        await connect(page, server.token);
        await expect(page.getByText('total runs')).toBeVisible();
        await answered;
        expect(calls).toEqual(['sign-out answered', 'sign-in sent', 'sign-in answered 200']);
        expect(await readStatus(page)).toBe(200);
      } finally {
        await browser.close();
        proxy.close();
      }
    });

    test('a sign-out that takes too long does not keep anyone out', async () => {
      const proxy = await proxyTo(server.base, { holdSignOutMs: HOLD_MS });
      const browser = await openBrowser(engine);
      try {
        const { page } = browser;
        await signInAndRead(page, server, proxy.base);
        const { pressed, answered } = await pressDisconnect(page);
        let done = false;
        void answered.then(() => (done = true));
        await connect(page, server.token);
        await expect(page.getByText('total runs')).toBeVisible({ timeout: HOLD_MS });
        const waited = Date.now() - pressed;
        expect(done, 'signed in before the sign-out was answered').toBe(false);
        expect(waited).toBeGreaterThan(SIGN_IN_WAITS_MS - 500);
        // The late answer takes this session's cookie: one more sign-in, which stays.
        await answered;
        await page.reload();
        await expect(signInScreen(page)).toBeVisible();
        await connect(page, server.token);
        await expect(page.getByText('total runs')).toBeVisible();
        expect(await readStatus(page)).toBe(200);
      } finally {
        await browser.close();
        proxy.close();
      }
    });

    test('with a large disk cache the page stays usable', async () => {
      test.setTimeout(240_000);
      const browser = await openBrowser(engine);
      try {
        const { page, context, profile } = browser;
        const first = await signInAndRead(page, server, server.base);
        const filler = await context.newPage();
        await filler.goto(`http://localhost:${other.port}/`);
        await filler.evaluate(async (entries) => {
          for (let i = 0; i < entries; i += 50) {
            await Promise.all(
              Array.from({ length: 50 }, async (_, j) => (await fetch(`/fill/${i + j}`)).arrayBuffer()),
            );
          }
        }, FILL_ENTRIES);
        await page.bringToFront();
        measured('profile folder before Disconnect (MiB)', megabytes(profile));
        await read(page, first);

        const calls = watchSessionCalls(page);
        const { pressed, answered } = await pressDisconnect(page);
        await expect(signInScreen(page)).toBeVisible();
        const screenMs = Date.now() - pressed;
        // At once, while the browser may still be emptying: ask, and sign in again.
        const healthMs = await page.evaluate(async () => {
          const from = performance.now();
          await fetch('/api/health', { cache: 'no-store' });
          return Math.round(performance.now() - from);
        });
        await connect(page, server.token);
        await expect(page.getByText('total runs')).toBeVisible();
        const connectedMs = Date.now() - pressed;
        const { response, ms } = await answered;
        measured('Disconnect to sign-in screen (ms)', screenMs);
        measured('Disconnect to answered sign-out (ms)', ms);
        measured('another request meanwhile (ms)', healthMs);
        measured('Disconnect to signed in again (ms)', connectedMs);
        measured('session calls', calls.join(', '));

        expect(response.ok()).toBe(true);
        await expect.poll(() => keptRead(page, first)).toBe(false);
        // The sign-in made meanwhile is still signed in.
        expect(await readStatus(page)).toBe(200);
        expect.soft(screenMs, 'the screen does not wait for the browser').toBeLessThan(5_000);
        expect.soft(healthMs, 'other requests are not held up').toBeLessThan(5_000);
        expect.soft(ms, 'the browser does answer').toBeLessThan(30_000);
      } finally {
        await browser.close();
      }
    });
  });
}
