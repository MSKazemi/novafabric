/**
 * Issue #282 — a refused run-stream handshake, in a real browser.
 *
 * Each connection starts with a ticket request (the page key in the
 * `X-Nova-Session` header); a 403 there clears the Runs list and shows the server's reason. A
 * failed stream handshake, which `EventSource` reports as a bare `error` with
 * no status, is asked once with `fetch`; anything but a 403 keeps the list.
 */
import { test, expect, type Page, type Request } from '@playwright/test';
import { TOKEN, makeRun, mockApi, runSearchPage } from './fixtures/dashboard';

const REASON = "scope 'read' required for GET /api/runs/stream; credential holds no recognised scope";

/** A returning session: its page key is already stored. */
async function seedSession(page: Page): Promise<void> {
  await page.addInitScript((key) => {
    localStorage.setItem('novafabric.serve-token', `@cookie:${key}`);
    localStorage.setItem('novafabric.serve-base', window.location.origin);
  }, TOKEN);
}

function streamRequests(page: Page): Request[] {
  const seen: Request[] = [];
  page.on('request', (r) => {
    if (new URL(r.url()).pathname === '/api/stream-ticket') seen.push(r);
  });
  return seen;
}

test('a 403 for the stream clears the Runs list and shows the refusal', async ({ page }) => {
  await seedSession(page);
  const requests = streamRequests(page);
  await mockApi(page, {
    '/api/runs/search': { body: runSearchPage({ items: [makeRun(1), makeRun(2)], nextCursor: null, totalApprox: 2 }) },
    '/api/stream-ticket': { status: 403, body: { detail: REASON } },
  });
  await page.goto('/dashboard?tab=runs');

  const alert = page.getByRole('alert').filter({ hasText: 'Access refused' });
  await expect(alert).toBeVisible();
  await expect(alert).toContainText(REASON);
  await expect(alert).toContainText('ask for a token whose scope can read the runs list');
  await expect(alert.getByRole('button', { name: 'Retry' })).toBeVisible();
  await expect(page.getByText('python job_1.py')).toHaveCount(0);

  // The ticket request sends the page key as a header, never in the URL.
  expect(requests.length).toBeGreaterThanOrEqual(1);
  expect(requests[0].url()).not.toContain(TOKEN);
  expect(await requests[0].headerValue('x-nova-session')).toBe(TOKEN);
  // The session is not ended by a 403.
  expect(await page.evaluate(() => localStorage.getItem('novafabric.serve-token'))).toBe(`@cookie:${TOKEN}`);
});

test('a list answer that arrives after the stream refusal does not undo it', async ({ page }) => {
  await seedSession(page);
  await mockApi(page, {
    '/api/runs/search': { body: runSearchPage({ items: [makeRun(1), makeRun(2)], nextCursor: null, totalApprox: 2 }) },
    '/api/stream-ticket': { status: 403, body: { detail: REASON } },
  });
  // The browser leaves the order of the two answers to chance. Hold the list answer
  // until the refusal is on screen, so the late order is the one this test runs.
  let release!: () => void;
  const refusalShown = new Promise<void>((resolve) => { release = resolve; });
  await page.route((url) => url.pathname === '/api/runs/search', async (route) => {
    await refusalShown;
    await route.fallback();
  });
  await page.goto('/dashboard?tab=runs');

  const alert = page.getByRole('alert').filter({ hasText: 'Access refused' });
  await expect(alert.getByRole('button', { name: 'Retry' })).toBeVisible();

  const answered = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/runs/search');
  release();
  await answered;
  // Let the page act on the answer: two frames after it arrived.
  await page.evaluate(() => new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done()))));

  // The refusal stands: the list is not restored beside it, and Retry is still offered.
  await expect(page.getByText('python job_1.py')).toHaveCount(0);
  await expect(alert).toHaveCount(1);
  await expect(alert).toContainText(REASON);
  await expect(alert.getByRole('button', { name: 'Retry' })).toBeVisible();
});

test('a 503 on the stream handshake keeps the Runs list', async ({ page }) => {
  await seedSession(page);
  await mockApi(page, {
    '/api/runs/search': { body: runSearchPage({ items: [makeRun(1), makeRun(2)], nextCursor: null, totalApprox: 2 }) },
    '/api/runs/stream': { status: 503, body: { detail: 'stream unavailable' } },
  });
  await page.goto('/dashboard?tab=runs');

  await expect(page.getByText('python job_1.py')).toBeVisible();
  // Give the probe time to answer; the list must still be there and no refusal shown.
  await page.waitForTimeout(1500);
  await expect(page.getByText('python job_1.py')).toBeVisible();
  await expect(page.getByText(/Access refused/)).toHaveCount(0);
});

test('a server without stream tickets is named, and the list stays', async ({ page }) => {
  await seedSession(page);
  await mockApi(page, {
    '/api/runs/search': { body: runSearchPage({ items: [makeRun(1), makeRun(2)], nextCursor: null, totalApprox: 2 }) },
    '/api/stream-ticket': { status: 405, body: { detail: 'Method Not Allowed' } },
  });
  await page.goto('/dashboard?tab=runs');

  await expect(page.getByText('Live updates need server >= 0.114.0')).toBeVisible();
  await expect(page.getByText(/reconnecting/)).toHaveCount(0);
  await expect(page.getByText('python job_1.py')).toBeVisible();
});
