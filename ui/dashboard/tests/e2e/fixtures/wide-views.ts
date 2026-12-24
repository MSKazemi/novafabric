/**
 * Dashboard views the accessibility spec opens with data in them, next to the
 * empty ones of `views.ts`: a finding that needs a row, a bundle or an open run
 * does not show on an empty page.
 */
import type { Locator, Page } from '@playwright/test';
import type { RouteTable } from './dashboard';

export const WIDE_VIEW_ROUTES: RouteTable = {
  '/api/evidence': {
    body: {
      count: 1, total: 1,
      bundles: [{
        bundle_id: '01MAKFP55EBAKEBDS0TJDZHJ6Y', run_id: '01MAKFP55EBAKEBDS0TJDZHJ6Y',
        timestamp: '2026-07-22T10:00:00Z', size_bytes: 2048, verified: true,
      }],
    },
  },
  '/api/cost/pricing': {
    body: {
      source: 'fixture', note: '',
      pricing: [{ model: 'model-x', input_price_per_1k_usd: 0.001, output_price_per_1k_usd: 0.002, cached_price_per_1k_usd: null }],
    },
  },
};

/** One run with a call of each kind, for the run views. */
export function capsuleRoutes(runId: string): RouteTable {
  return {
    [`/api/runs/${runId}`]: {
      body: {
        run_id: runId,
        manifest: { run_id: runId, status: 'success' },
        capsule_yaml: `run_id: ${runId}\n`,
        model_calls: [{ model_call_id: 'MC-1', 'gen_ai.request.model': 'model-x', status: 'success', started_at: '2026-01-01T10:00:00.000+00:00', latency_ms: 100 }],
        tool_calls: [{ tool_call_id: 'TC-1', tool_name: 'fetch', status: 'success', started_at: '2026-01-01T10:00:01.000+00:00' }],
        trace: [{ span_id: 's1', name: 'root', started_at: '2026-01-01T10:00:00Z', duration_ms: 400 }],
      },
    },
  };
}

export const WIDE_VIEWS: Array<{ query: string; ready: (page: Page) => Locator }> = [
  { query: 'tab=registry', ready: (p) => p.getByRole('region', { name: 'Asset spec' }) },
  { query: 'tab=capture', ready: (p) => p.getByRole('heading', { level: 2, name: 'Capture from your terminal' }) },
  { query: 'tab=policy', ready: (p) => p.getByRole('heading', { level: 2, name: 'Policy Test Suite' }) },
  { query: 'tab=seal', ready: (p) => p.getByRole('heading', { level: 2, name: 'NovaSeal Maker-Checker' }) },
  { query: 'tab=cost', ready: (p) => p.getByRole('region', { name: 'Price table' }) },
  { query: 'tab=evidence', ready: (p) => p.getByRole('columnheader', { name: 'Download' }) },
  { query: 'tab=runs&run=run-001', ready: (p) => p.getByRole('heading', { level: 2, name: 'run-001' }) },
  { query: 'tab=runs&run=run-001&view=trace', ready: (p) => p.getByRole('heading', { level: 2, name: 'run-001' }) },
];
