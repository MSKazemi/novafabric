/**
 * Stale status and stale answers in a real browser (issue #261).
 *
 * The Runs list must not read as current while its stream cannot reconnect,
 * must reload what it missed once the stream is back, and must not let a late
 * answer for an older search replace the rows and total of the newer one.
 *
 * The server is mocked by route interception; all data is synthetic. A mocked
 * stream response ends as soon as it is delivered, so "open, then dropped" is
 * one 200 answer, and the stream here never pushes a run: a run created during
 * the gap can only reach the list through the reload after a reconnect.
 */
import { test, expect, type Page } from '@playwright/test';
import { gotoDashboard, makeRun, mockApi, runSearchPage } from './fixtures/dashboard';

const run = (i: number, name: string) => ({ ...makeRun(i), command: ['python', `${name}.py`] });

const freshness = (page: Page) => page.locator('[data-freshness]').filter({ hasText: 'Runs list:' });

test('a stream that cannot reconnect never reads live, and a reconnect reloads the missed runs', async ({
  page,
}) => {
  test.setTimeout(120_000);
  const items = [run(1, 'before_gap')];
  let serverUp = false;
  let streamCalls = 0;
  let reopened = 0;

  await mockApi(page);
  await page.route(
    (url) => url.pathname === '/api/runs/search',
    (route) => {
      const failedOnly = new URL(route.request().url()).searchParams.has('status');
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(runSearchPage({ items: failedOnly ? [] : items })),
      });
    },
  );
  await page.route(
    (url) => url.pathname === '/api/runs/stream',
    (route) => {
      streamCalls += 1;
      // The first handshake opens (and drops at once); later ones fail until the server is back.
      if (streamCalls === 1 || serverUp) {
        if (serverUp) reopened += 1;
        return route.fulfill({ status: 200, contentType: 'text/event-stream', body: ': ok\n\n' });
      }
      return route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'stream unavailable' }),
      });
    },
  );

  await gotoDashboard(page, 'tab=runs');
  await expect(page.getByText('python before_gap.py')).toBeVisible();

  // At least one retry has been made and failed.
  await expect.poll(() => streamCalls, { timeout: 15_000 }).toBeGreaterThanOrEqual(2);
  await expect(freshness(page)).toHaveAttribute('data-freshness', 'reconnecting');
  await expect(freshness(page)).toContainText('reconnecting');

  // Down for half a minute: the server is unreachable, whatever the browser says.
  await expect(freshness(page)).toHaveAttribute('data-freshness', 'offline', { timeout: 45_000 });
  await expect(freshness(page)).toContainText('offline — showing data from');
  // The rows loaded before the gap stay, under that label.
  await expect(page.getByText('python before_gap.py')).toBeVisible();

  items.unshift(run(2, 'during_gap'));
  await expect(page.getByText('python during_gap.py')).toHaveCount(0);
  serverUp = true;

  await expect(page.getByText('python during_gap.py')).toBeVisible({ timeout: 40_000 });
  expect(reopened).toBeGreaterThanOrEqual(1);
});

test('a browser that reports no network still loads from its server and reads live', async ({
  page,
}) => {
  await page.addInitScript(() => {
    Object.defineProperty(Navigator.prototype, 'onLine', { configurable: true, get: () => false });
  });
  await mockApi(page);
  let streamCalls = 0;
  await page.route(
    (url) => url.pathname === '/api/runs/search',
    (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(runSearchPage({ items: [run(1, 'on_loopback')] })),
      }),
  );
  await page.route(
    (url) => url.pathname === '/api/runs/stream',
    (route) => {
      streamCalls += 1;
      return route.fulfill({ status: 200, contentType: 'text/event-stream', body: ': ok\n\n' });
    },
  );
  await gotoDashboard(page, 'tab=runs');

  await expect(page.getByText('python on_loopback.py')).toBeVisible();
  await expect.poll(() => streamCalls).toBeGreaterThanOrEqual(1);
  await expect(freshness(page)).not.toHaveAttribute('data-freshness', 'offline');
});

test('a late answer for an older search does not replace the newer rows or total', async ({ page }) => {
  let releaseOld: () => void = () => {};
  const oldHeld = new Promise<void>((resolve) => {
    releaseOld = resolve;
  });
  const answers: Record<string, ReturnType<typeof runSearchPage>> = {
    '': runSearchPage({ items: [run(1, 'unfiltered')] }),
    alpha: runSearchPage({ items: [run(2, 'alpha')], totalApprox: 999 }),
    beta: runSearchPage({ items: [run(3, 'beta')], totalApprox: 7 }),
  };

  await mockApi(page);
  await page.route(
    (url) => url.pathname === '/api/runs/search',
    async (route) => {
      const params = new URL(route.request().url()).searchParams;
      const q = params.get('q') ?? '';
      const body = params.has('status') ? runSearchPage({ items: [] }) : answers[q];
      if (q === 'alpha' && !params.has('status')) await oldHeld;
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body ?? answers['']) });
    },
  );

  await gotoDashboard(page, 'tab=runs');
  await expect(page.getByText('python unfiltered.py')).toBeVisible();

  const search = page.getByRole('searchbox', { name: 'Search run_id or command' });
  const listRequest = (q: string) => (url: string) => {
    const u = new URL(url);
    return u.pathname === '/api/runs/search' && u.searchParams.get('q') === q && !u.searchParams.has('status');
  };
  const oldSent = page.waitForRequest((r) => listRequest('alpha')(r.url()));
  await search.fill('alpha');
  await oldSent;
  await search.fill('beta');
  await expect(page.getByText('python beta.py')).toBeVisible();

  const oldAnswered = page.waitForResponse((r) => listRequest('alpha')(r.url()));
  releaseOld();
  await (await oldAnswered).finished();
  // Two frames, so a wrongly applied answer would have been rendered.
  await page.evaluate(
    () => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))),
  );

  await expect(page.getByText('python beta.py')).toBeVisible();
  await expect(page.getByText('python alpha.py')).toHaveCount(0);
  const heading = page.getByRole('heading', { level: 2 }).filter({ hasText: /^Runs\s*\(/ });
  await expect(heading).toContainText('of ~7)');
  await expect(heading).not.toContainText('999');
});
