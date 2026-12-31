/**
 * Cross-tenant isolation in a real browser (issue #261).
 *
 * Two tenants hold two keys. The mocked server answers by the bearer token the
 * dashboard sends, the way `nova serve` answers by the key's tenant: tenant A
 * sees its own runs only, and a run of tenant B is `404` (the server must not
 * reveal that it exists) or `403` for tenant A. This drives the production
 * build and asserts that tenant B's run id and data never reach the page:
 *
 * - the Runs list for A lists A's runs and not B's;
 * - a deep link to B's run id shows a named refusal, never B's capsule;
 * - the same holds when the server says 403 instead of 404;
 * - tenant B, with its own key, does see its run (the mock is not just empty).
 *
 * The tampered-capsule half of #261 lives in `proof-status.spec.ts`.
 */
import { test, expect, type Page, type Route } from '@playwright/test';
import { defaultRoutes, makeRun, nav, runSearchPage, seedConnection } from './fixtures/dashboard';

const TOKEN_A = 'e2e-tenant-a-token';
const TOKEN_B = 'e2e-tenant-b-token';

/** Run ids and a marker that appears only in tenant B's capsule body. */
const RUN_A = 'run-a-001';
const RUN_B = 'run-b-001';
const B_SECRET = 'python tenant_b_secret_job.py';

const runOf = (id: string, command: string) => ({ ...makeRun(1), run_id: id, command: command.split(' ') });
const SUMMARY_A = runOf(RUN_A, 'python tenant_a_job.py');
const SUMMARY_B = runOf(RUN_B, B_SECRET);

function capsuleOf(id: string, command: string) {
  return {
    run_id: id, capsule_path: `/capsules/${id}`, manifest: { run_id: id, command: command.split(' ') },
    trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
  };
}

/** What the server returns for a run the caller's tenant does not own. */
type Foreign = { status: 404 | 403; detail: string };

/**
 * Answer `/api/**` by the session's page key: each sees only its own run.
 * `foreign` is the answer for another tenant's run; `served` records every
 * request the page made, with the status it got.
 */
async function mockTenants(page: Page, foreign: Foreign) {
  const served: { path: string; status: number }[] = [];
  const base = defaultRoutes();
  const own = (token: string | undefined) =>
    token === TOKEN_A ? { summary: SUMMARY_A, id: RUN_A, command: 'python tenant_a_job.py' }
      : token === TOKEN_B ? { summary: SUMMARY_B, id: RUN_B, command: B_SECRET }
        : null;

  await page.route((url) => url.pathname.startsWith('/api/'), (route: Route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const token = request.headers()['x-nova-session'] ?? '';
    const mine = own(token);
    const reply = (status: number, body: unknown) => {
      served.push({ path, status });
      return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    };

    // The shell asks for health and version before it has sent a key, as `nova serve`
    // answers them without one. Everything else needs a known key.
    if (!mine && !token && (path === '/api/health' || path === '/api/version')) {
      return reply(200, base[path].body);
    }
    if (!mine) return reply(401, { detail: 'invalid token' });
    if (path === '/api/runs') {
      return reply(200, { ...base['/api/runs'].body as object, runs: [mine.summary], count: 1, total: 1 });
    }
    if (path === '/api/runs/search') {
      return reply(200, runSearchPage({ items: [mine.summary], nextCursor: null, totalApprox: 1 }));
    }
    // What the Evidence and Ops screens read, so each has data of the session's own to show.
    if (path === '/api/evidence') {
      const bundle = { bundle_id: mine.id, run_id: mine.id, timestamp: '2026-07-21T10:00:00Z', size_bytes: 1024, verified: true };
      return reply(200, { bundles: [bundle], count: 1, total: 1 });
    }
    if (path === '/api/doctor') {
      return reply(200, { ok: true, checks: [{ name: 'store', ok: true, detail: mine.command }] });
    }
    const m = /^\/api\/runs\/([^/]+)$/.exec(path);
    // Only the two runs are runs: `/api/runs/stream` has the same shape, and answering it
    // as another tenant's run cleared the list whenever it came after the list had loaded.
    const id = m ? decodeURIComponent(m[1]) : '';
    if (id === RUN_A || id === RUN_B) {
      return id === mine.id
        ? reply(200, capsuleOf(id, mine.command))
        : reply(foreign.status, { detail: foreign.detail });
    }
    const spec = base[path];
    return spec
      ? reply(spec.status ?? 200, spec.body)
      : reply(404, { detail: `not mocked: ${path}` });
  });
  return served;
}

async function openAs(page: Page, token: string, query: string) {
  await seedConnection(page, token);
  await page.goto(`/dashboard?${query}`);
  await expect(nav(page)).toBeVisible();
}

/** Nothing of tenant B may be on the page, by id or by content. */
async function expectNoTenantB(page: Page) {
  await expect(page.getByText(RUN_B)).toHaveCount(0);
  await expect(page.getByText('tenant_b_secret_job')).toHaveCount(0);
}

test('tenant A lists its own runs and never tenant B\'s', async ({ page }) => {
  const served = await mockTenants(page, { status: 404, detail: 'run not found' });
  await openAs(page, TOKEN_A, 'tab=runs');

  await expect(page.getByText('python tenant_a_job.py')).toBeVisible();
  await expectNoTenantB(page);
  expect(served.some((r) => r.path === '/api/runs/search' && r.status === 200)).toBe(true);
  // Nothing in the session ever asked for B's run.
  expect(served.filter((r) => r.path.includes(RUN_B))).toEqual([]);
});

test('a direct link to tenant B\'s run shows a not-found state and no data', async ({ page }) => {
  const served = await mockTenants(page, { status: 404, detail: 'run not found' });
  await openAs(page, TOKEN_A, `tab=runs&run=${RUN_B}`);

  await expect(page.getByText(/Could not load run detail/)).toBeVisible();
  await expect(page.getByText(/no run with this ID is in the store/)).toBeVisible();
  await expect(page.getByText('tenant_b_secret_job')).toHaveCount(0);
  // The only answer the page got for B's run was the 404, never a 200.
  const answers = served.filter((r) => r.path === `/api/runs/${RUN_B}`);
  expect(answers.length).toBeGreaterThanOrEqual(1);
  expect(answers.every((r) => r.status === 404)).toBe(true);
  // The list still shows only A's run.
  await expect(page.getByText('python tenant_a_job.py')).toBeVisible();
});

test('a 403 for tenant B\'s run reads as refused, with no data', async ({ page }) => {
  await mockTenants(page, { status: 403, detail: 'run belongs to another tenant' });
  await openAs(page, TOKEN_A, `tab=runs&run=${RUN_B}`);

  // A 403 on a run refuses its detail, with the server's reason; it is never read as an
  // empty or successful result. The list of the session's own runs stays.
  await expect(page.getByRole('alert')).toContainText('Refused: run detail');
  await expect(page.getByRole('alert')).toContainText('run belongs to another tenant');
  await expect(page.getByText('python tenant_a_job.py')).toBeVisible();
  await expectNoTenantB(page);
});

// A starting view (Appearance) moves sections and the first screen. It grants nothing.
// `own` is tenant A's data on that screen: nothing of B is looked for until it has loaded.
for (const { view, screen, own } of [
  { view: 'developer', screen: 'Runs', own: 'python tenant_a_job.py' },
  { view: 'evidence', screen: 'Evidence', own: RUN_A },
  { view: 'operations', screen: 'Ops', own: 'python tenant_a_job.py' },
]) {
  test(`the ${view} starting view leaves a refused run refused`, async ({ page }) => {
    await page.addInitScript((v) => {
      try { localStorage.setItem('novafabric.starting-view', v); } catch { /* a frame without storage */ }
    }, view);
    await mockTenants(page, { status: 403, detail: 'run belongs to another tenant' });
    await openAs(page, TOKEN_A, `tab=runs&run=${RUN_B}`);
    await expect(page.getByRole('alert')).toContainText('run belongs to another tenant');
    await expectNoTenantB(page);

    // Its own first screen holds nothing of tenant B either.
    await page.goto('/dashboard');
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(screen);
    await expect(page.getByText(own).first()).toBeVisible();
    await expectNoTenantB(page);
  });
}

test('tenant B, with its own key, does see its run (the mock is not just empty)', async ({ page }) => {
  await mockTenants(page, { status: 404, detail: 'run not found' });
  await openAs(page, TOKEN_B, 'tab=runs');

  await expect(page.getByText(B_SECRET)).toBeVisible();
  await expect(page.getByText('python tenant_a_job.py')).toHaveCount(0);
});
