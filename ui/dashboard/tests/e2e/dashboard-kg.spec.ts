/**
 * The KG tab (ADR-0067): what an operator sees when the Capsule Knowledge Graph store is
 * connected, not initialised, missing its KuzuDB extra, or not mounted on the server.
 *
 * Every /api call is answered by the fixture table, so this runs without a server. The store
 * status card appears only when the server has the store; a missing extra or route replaces
 * the store panels with one "not available here" notice (data-testid="feature-unavailable").
 */
import { test, expect } from '@playwright/test';
import { gotoDashboard, mockApi, VERSION } from './fixtures/dashboard';

const KG_STATUS = {
  store: 'kuzu',
  store_health: 'ok',
  db_path: '/var/lib/nova/kg',
  edge_count: 42,
  node_counts: { Agent: 3, Model: 2 },
};

const QUEUE_EMPTY = { ok: true, count: 0, items: [] };
const QUEUE_STATS = { ok: true, pending: 0, approved: 0, rejected: 0 };

/** `/api/doctor` → `extras`: the scale-kg extra installed, or missing its kuzu package. */
const DOCTOR_KUZU_PRESENT = {
  ok: true,
  extras: [{ name: 'scale-kg', installed: true, requires: ['kuzu'], missing: [] }],
};
const DOCTOR_KUZU_MISSING = {
  ok: true,
  extras: [
    {
      name: 'scale-kg',
      installed: false,
      requires: ['kuzu'],
      missing: ['kuzu'],
      install: "pip install 'novafabric[scale-kg]'",
    },
  ],
};

const STORE_OK = {
  '/api/kg/status': { body: KG_STATUS },
  '/api/doctor': { body: DOCTOR_KUZU_PRESENT },
  '/api/kg/entity-queue': { body: QUEUE_EMPTY },
  '/api/kg/entity-queue/stats': { body: QUEUE_STATS },
};

test.describe('KG tab', () => {
  test('a connected store shows its status and the review panels, with no notice', async ({ page }) => {
    await mockApi(page, STORE_OK);
    const statusRequest = page.waitForRequest((r) => new URL(r.url()).pathname === '/api/kg/status');

    await gotoDashboard(page, 'tab=kg');

    await statusRequest;
    await expect(page.getByRole('heading', { name: 'Capsule Knowledge Graph' })).toBeVisible();
    await expect(page.getByText('KG Store Status')).toBeVisible();
    await expect(page.getByText('KG Store Status')).toBeVisible();
    await expect(page.getByText('total edges')).toBeVisible();
    await expect(page.getByText('42', { exact: true })).toBeVisible();
    await expect(page.getByText('/var/lib/nova/kg')).toBeVisible();
    await expect(page.getByTestId('feature-unavailable')).toHaveCount(0);
  });

  test('an uninitialised store says so in its status badge', async ({ page }) => {
    await mockApi(page, {
      ...STORE_OK,
      '/api/kg/status': { body: { ...KG_STATUS, store_health: 'not_initialised', edge_count: 0 } },
    });

    await gotoDashboard(page, 'tab=kg');

    await expect(page.getByText('KG Store Status')).toBeVisible();
    await expect(page.getByText('not_initialised', { exact: true })).toBeVisible();
  });

  test('without KuzuDB the tab names the missing package once and shows no store panels', async ({ page }) => {
    await mockApi(page, {
      ...STORE_OK,
      '/api/doctor': { body: DOCTOR_KUZU_MISSING },
    });

    await gotoDashboard(page, 'tab=kg');

    const notice = page.getByTestId('feature-unavailable');
    await expect(notice).toHaveCount(1);
    await expect(notice).toHaveAttribute('aria-label', /Capsule Knowledge Graph store: not available here/);
    await expect(notice).toContainText('kuzu');
    await expect(notice).toContainText("pip install 'novafabric[scale-kg]'");
    await expect(page.getByText('KG Store Status')).toHaveCount(0);
  });

  test('a server that does not mount the KG routes says so and shows no store panels', async ({ page }) => {
    await mockApi(page, {
      ...STORE_OK,
      '/api/version': {
        body: {
          ...VERSION,
          capabilities: VERSION.capabilities.filter((c) => c !== 'knowledge_graph'),
        },
      },
    });

    await gotoDashboard(page, 'tab=kg');

    const notice = page.getByTestId('feature-unavailable');
    await expect(notice).toHaveCount(1);
    await expect(notice).toHaveAttribute('aria-label', /Capsule Knowledge Graph store: not available here/);
    await expect(page.getByText('KG Store Status')).toHaveCount(0);
  });
});
