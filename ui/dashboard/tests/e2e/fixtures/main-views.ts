/**
 * The shell and the five main views as the picture tests and the forced-colors check open them:
 * fixed data, a fixed clock and a run stream that opens and then says nothing, so that two
 * visits draw the same screen.
 */
import { expect, type Locator, type Page } from '@playwright/test';
import { gotoDashboard, mockApi, type RouteTable } from './dashboard';
import { DIFF } from './diff';
import { capsuleRoutes, WIDE_VIEW_ROUTES } from './wide-views';

export const WIDTHS = [390, 768, 1024, 1440] as const;
export const THEMES = ['light', 'dark'] as const;

/** After every date in the fixtures, so that "n hr ago" is the same on every day. */
const NOW = new Date('2026-07-29T12:00:00Z');

const ROUTES: RouteTable = {
  ...WIDE_VIEW_ROUTES,
  ...capsuleRoutes('run-001'),
  '/api/diff': { body: DIFF },
  '/api/admin/tokens': {
    body: {
      session_token_fingerprint: 'fp-session',
      tokens: [
        { label: 'ci-pipeline', fingerprint: 'fp-session', created_at: '2026-07-20T09:00:00Z', revoked: false },
        { label: 'old-laptop', fingerprint: 'fp-revoked', created_at: '2026-06-02T09:00:00Z', revoked: true },
      ],
    },
  },
  '/api/admin/roles': { body: { server_mode: false, roles: [], message: 'Roles are not configured in local mode.' } },
  '/api/admin/api-keys': {
    body: {
      total: 1,
      keys: [{
        key_id: 'key-ci', owner: 'ci-runner', roles: ['reader'], workspace: null, created_at: '2026-07-20T09:00:00Z',
        expires_at: null, last_used_at: null, revoked_at: null, status: 'active',
      }],
    },
  },
  '/api/cost/report': { body: { ok: true, totals: { cost_usd: 1.25 }, by_model: [{ calls: 6 }] } },
};

/** The two runs the comparison names, each with the records of its own side. */
const capsule = (runId: string, models: string[], tools: string[]) => ({
  body: {
    run_id: runId,
    manifest: { run_id: runId, status: 'success' },
    model_calls: models.map((id) => ({ model_call_id: id, 'gen_ai.request.model': 'model-x', status: 'success' })),
    tool_calls: tools.map((id) => ({ tool_call_id: id, tool_name: 'fetch', status: 'success' })),
    trace: [],
  },
});

const DIFF_CAPSULES: RouteTable = {
  '/api/runs/run-001': capsule('run-001', ['MC-1', 'MC-2'], ['TC-1']),
  '/api/runs/run-002': capsule('run-002', ['MC-1', 'MC-2', 'MC-3'], []),
};

export interface MainView {
  name: string;
  query: string;
  /** Something only the view with its data in it shows. */
  ready: (page: Page) => Locator;
  /** Answers that only this view needs, over the shared ones. */
  routes?: RouteTable;
  /** Leave the content area blank: the picture is of the sidebar and the header alone. */
  shellOnly?: boolean;
}

export const MAIN_VIEWS: MainView[] = [
  { name: 'shell', query: '', shellOnly: true, ready: (p) => p.getByRole('heading', { name: 'System Health' }) },
  { name: 'home', query: '', ready: (p) => p.getByRole('heading', { name: 'System Health' }) },
  { name: 'runs', query: 'tab=runs&run=run-001', ready: (p) => p.getByRole('heading', { level: 2, name: 'run-001' }) },
  { name: 'diff', query: 'tab=diff&run_a=run-001&run_b=run-002', routes: DIFF_CAPSULES, ready: (p) => p.getByTestId('aligned-diff') },
  { name: 'evidence', query: 'tab=evidence', ready: (p) => p.getByRole('columnheader', { name: 'Download' }) },
  { name: 'admin', query: 'tab=admin', ready: (p) => p.getByRole('cell', { name: 'ci-runner' }) },
];

export async function openMainView(
  page: Page, view: MainView, width: number, theme: (typeof THEMES)[number],
): Promise<void> {
  await page.setViewportSize({ width, height: 900 });
  await page.emulateMedia({ colorScheme: theme });
  await page.clock.setFixedTime(NOW);
  await page.addInitScript((t) => {
    try { localStorage.setItem('novafabric.theme', t); } catch { /* storage unavailable */ }
    window.EventSource = class {
      onopen: ((e: Event) => void) | null = null;
      constructor() { setTimeout(() => this.onopen?.(new Event('open')), 0); }
      addEventListener() {}
      close() {}
    } as unknown as typeof EventSource;
  }, theme);
  await mockApi(page, { ...ROUTES, ...view.routes });
  await gotoDashboard(page, view.query);
  await expect(view.ready(page)).toBeVisible();
  await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
  await page.waitForLoadState('networkidle');
  await expect(page.getByText(/view hit an error/)).toHaveCount(0);
  await page.evaluate(() => document.fonts.ready);
  if (view.shellOnly) {
    await page.addStyleTag({ content: 'main > div:last-child { visibility: hidden !important; }' });
  }
}
