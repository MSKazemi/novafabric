/**
 * #276 — an operations view whose figures have nothing to open says so, and
 * shows no tile for a value the server never fills.
 *
 * `@/lib/api` is NOT mocked: only `fetch` is stubbed.
 */
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import AnalyticsTab from '@/components/dashboard/tabs/AnalyticsTab';
import CaptureTab from '@/components/dashboard/tabs/CaptureTab';
import HomeTab from '@/components/dashboard/tabs/HomeTab';
import CollectorCard from '@/components/dashboard/tabs/infra/CollectorCard';
import ObjectStoreCard from '@/components/dashboard/tabs/infra/ObjectStoreCard';
import OpsTab from '@/components/dashboard/tabs/OpsTab';
import StorageTab from '@/components/dashboard/tabs/StorageTab';
import { ADAPTER_LIMIT, ANALYTICS_LIMIT, COLLECTOR_LIMIT, HEALTH_LIMIT, OBJECT_STORE_LIMIT } from '@/lib/metricLimits';

const answers: Record<string, unknown> = {
  '/api/doctor': { ok: true, checks: [] },
  '/api/ops/daemon-status': { alive: true },
  '/api/storage/stats': {
    configured: true, backend_type: 'local-wal', total_chunks: 2,
    worm_score: null, manifest_chain_head: null, last_put_p99_ms: null,
  },
  '/api/storage/manifest-chain': { configured: true, entries: [] },
  '/api/infra/collector': { detected: true, stale: false, spool_lag: 0 },
  '/api/health': {
    ok: true, version: '1', backend_type: 'sqlite', db_path: '~/registry.db',
    keystore_ok: true, opa_available: true, novaseal_configured: true, schema_version: '0.1.0',
  },
  '/api/analytics/summary': {
    buckets: [{
      bucket: '2026-12-01', run_count: 2, failed_count: 1, model_call_count: 3, tool_call_count: 4,
      duration_samples: 2, duration_ms_p50: 10, duration_ms_p95: 20, duration_ms_max: 20,
    }],
    totals: { run_count: 2, failed_count: 1, model_call_count: 3, tool_call_count: 4 },
    since: null, until: null, aggregate: { computable: true },
  },
  '/api/adapters': { adapters: [{ id: 'a', framework: 'a-framework', framework_installed: true, available: true }] },
};

beforeEach(() => {
  localStorage.setItem('novafabric.serve-token', 'tok');
  localStorage.setItem('novafabric.serve-base', 'http://127.0.0.1:4321');
  vi.stubGlobal('fetch', vi.fn((url: string) => {
    const path = new URL(url).pathname;
    return path in answers
      ? Promise.resolve(new Response(JSON.stringify(answers[path])))
      : new Promise<Response>(() => {});
  }));
});
afterEach(() => {
  localStorage.clear();
  cleanup();
  vi.unstubAllGlobals();
});

describe('operations views state their limit', () => {
  it('Ops says a diagnostic row has no drill-down', () => {
    render(<OpsTab />);
    expect(screen.getByText(/No drill-down: each row/)).toBeTruthy();
  });

  it('Storage states it for the object store and the collector', async () => {
    render(<StorageTab />);
    expect(await screen.findByText(OBJECT_STORE_LIMIT)).toBeTruthy();
    expect(await screen.findByText(COLLECTOR_LIMIT)).toBeTruthy();
  });

  it('the Infra object store card states it', async () => {
    render(<ObjectStoreCard />);
    expect(await screen.findByText(OBJECT_STORE_LIMIT)).toBeTruthy();
  });

  it('the Infra collector card states it', async () => {
    render(<CollectorCard />);
    expect(await screen.findByText(COLLECTOR_LIMIT)).toBeTruthy();
  });
});

describe('object store views show no tile for an uncollected value', () => {
  const uncollected = ['WORM score', 'Put p99', 'put_capsule p99', 'Chain head'];

  it.each([['Storage', StorageTab], ['Infra', ObjectStoreCard]])('%s', async (_name, View) => {
    render(<View />);
    await screen.findByText(OBJECT_STORE_LIMIT);
    expect(screen.getByText(/^Chunks:?$/)).toBeTruthy(); // the Infra row adds a colon
    for (const label of uncollected) expect(screen.queryByText(label)).toBeNull();
  });
});

describe('status marks say what they checked', () => {
  it('System Health says that its marks show presence, not working parts', async () => {
    render(<HomeTab onNavigate={() => {}} />);
    expect(await screen.findByText('Key store: found')).toBeTruthy();
    expect(screen.getByText(HEALTH_LIMIT)).toBeTruthy();
  });

  it('Analytics says what its tiles count and that they open nothing', async () => {
    render(<AnalyticsTab />);
    expect(await screen.findByText(ANALYTICS_LIMIT)).toBeTruthy();
    expect(ANALYTICS_LIMIT).toMatch(/^No drill-down/);
    expect(ANALYTICS_LIMIT).toContain('other than success');
    expect(ANALYTICS_LIMIT).toContain('no recorded duration');
  });

  it('the adapter list says that an installed framework is not a captured run', async () => {
    render(<CaptureTab />);
    expect(await screen.findByText('a-framework')).toBeTruthy();
    expect(screen.getByText(ADAPTER_LIMIT)).toBeTruthy();
  });
});
