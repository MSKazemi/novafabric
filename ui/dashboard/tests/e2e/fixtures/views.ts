/**
 * The seven dashboard views the accessibility specs scan, with the fixture data
 * each needs and one element that only the loaded view renders (#280).
 * Shared by `dashboard-a11y.spec.ts` and `dashboard-reflow.spec.ts`, so both
 * check the same views.
 */
import type { Locator, Page } from '@playwright/test';

const EDGE = (id: string, source: string, target: string) => ({
  edge_id: id, edge_type: 'consumed', source, target, capsule_run_id: 'run-001',
  confidence: 'declared', created_at: '2026-07-22T10:00:00Z', direction: 'forward',
  schema_version: '1', emitter: { name: 'nova', version: '0.95.0' },
});

/** The install command `nova doctor --check-extras` prints for the otlp extra. */
export const OTLP_INSTALL = "pip install 'novafabric[otlp]'";

/**
 * A doctor result whose checks are all ok but which reports one optional extra
 * as not installed: the Ops tab then shows the support handoff in its
 * `missing-extra` state (#312), with a copy-only install command.
 */
export const DOCTOR_MISSING_EXTRA = {
  ok: true,
  checks: [{ name: 'capsule_dir', ok: true, detail: '/tmp/capsules' }],
  extras: [
    { name: 'otlp', installed: false, requires: ['opentelemetry-proto'], missing: ['opentelemetry-proto'], install: OTLP_INSTALL },
    { name: 'serve', installed: true, requires: ['fastapi'], missing: [], install: "pip install 'novafabric[serve]'" },
  ],
};

/** Data for the views whose routes the default fixture table does not answer. */
export const VIEW_ROUTES = {
  '/api/doctor': { body: DOCTOR_MISSING_EXTRA },
  '/api/lineage/edges': {
    body: { count: 2, total: 2, edges: [EDGE('E1', 'asset:dataset/a', 'run:run-001'), EDGE('E2', 'run:run-001', 'asset:model/b')] },
  },
  '/api/audit': {
    body: {
      count: 1, next_cursor: null,
      entries: [{ ts: '2026-07-22T10:00:00Z', action: 'serve.start', result: 'ok', cli_equivalent: 'nova serve' }],
    },
  },
};

/**
 * Each view, and one element only that view renders once its data has loaded.
 * axe runs only after that element is visible: an error boundary, an error
 * banner or a loading fallback would otherwise pass the scan with nothing in it
 * (the shell's h1 names the view even then).
 */
export const VIEWS: Array<{ tab: string; ready: (page: Page) => Locator; disable?: string[] }> = [
  { tab: 'home', ready: (p) => p.getByRole('heading', { name: 'System Health' }) },
  { tab: 'runs', ready: (p) => p.getByRole('button', { name: /python job_1\.py/ }) },
  { tab: 'evidence', ready: (p) => p.getByRole('region', { name: 'Evidence bundles' }) },
  { tab: 'compliance', ready: (p) => p.getByRole('tablist', { name: 'Compliance areas' }) },
  { tab: 'diff', ready: (p) => p.getByRole('searchbox', { name: 'Filter recent runs' }) },
  { tab: 'audit', ready: (p) => p.getByRole('row', { name: /serve\.start/ }) },
  // The local troubleshooting / support handoff panel (#312), in its missing-extra state.
  {
    tab: 'ops',
    ready: (p) => p.getByRole('region', { name: 'Local troubleshooting' })
      .getByRole('button', { name: `Copy ${OTLP_INSTALL}`, exact: true }),
  },
  // Same React Flow exemptions as a11y.spec.ts, scoped to the one view that renders it.
  {
    tab: 'lineage',
    ready: (p) => p.getByRole('region', { name: 'Lineage explorer' }),
    disable: ['duplicate-id-active', 'aria-prohibited-attr'],
  },
];
