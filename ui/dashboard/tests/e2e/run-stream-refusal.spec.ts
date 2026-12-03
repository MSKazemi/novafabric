/**
 * Issue #282 — a refused run-stream handshake, in a real browser.
 *
 * `EventSource` reports a 403 on its handshake as a bare `error` event with no
 * status. The dashboard then asks the stream URL once with `fetch` (token in the
 * `Authorization` header) to read the status; a 403 clears the Runs list and
 * shows the server's reason. Any other failure (here a 503) keeps the list.
 */
import { test, expect, type Page, type Request } from '@playwright/test';
import { TOKEN, makeRun, mockApi, runSearchPage } from './fixtures/dashboard';

const REASON = "scope 'read' required for GET /api/runs/stream; credential holds no recognised scope";

/** The token is already stored (a returning session), not passed in the URL. */
async function seedToken(page: Page): Promise<void> {
  await page.addInitScript((token) => {
    localStorage.setItem('novafabric.serve-token', token);
    localStorage.setItem('novafabric.serve-base', window.location.origin);
  }, TOKEN);
}

function streamRequests(page: Page): Request[] {
  const seen: Request[] = [];
  page.on('request', (r) => {
    if (new URL(r.url()).pathname === '/api/runs/stream') seen.push(r);
  });
  return seen;
}

test('a 403 on the stream handshake clears the Runs list and shows the refusal', async ({ page }) => {
  await seedToken(page);
  const requests = streamRequests(page);
  await mockApi(page, {
    '/api/runs/search': { body: runSearchPage({ items: [makeRun(1), makeRun(2)], nextCursor: null, totalApprox: 2 }) },
    '/api/runs/stream': { status: 403, body: { detail: REASON } },
  });
  await page.goto('/dashboard?tab=runs');

  const alert = page.getByRole('alert').filter({ hasText: 'Access refused' });
  await expect(alert).toBeVisible();
  await expect(alert).toContainText(REASON);
  await expect(alert).toContainText('ask for a token whose scope can read the runs list');
  await expect(alert.getByRole('button', { name: 'Retry' })).toBeVisible();
  await expect(page.getByText('python job_1.py')).toHaveCount(0);

  // The probe sent the token as a header; only the EventSource carries it in the URL.
  const probes = requests.filter((r) => !new URL(r.url()).searchParams.has('token'));
  expect(probes.length).toBeGreaterThanOrEqual(1);
  expect(await probes[0].headerValue('authorization')).toBe(`Bearer ${TOKEN}`);
  // The session is not ended by a 403.
  expect(await page.evaluate(() => localStorage.getItem('novafabric.serve-token'))).toBe(TOKEN);
});

test('a 503 on the stream handshake keeps the Runs list', async ({ page }) => {
  await seedToken(page);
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
