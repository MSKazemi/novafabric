/**
 * #276 — an operations view whose figures have nothing to open says so.
 *
 * `@/lib/api` is NOT mocked: only `fetch` is stubbed.
 */
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import CollectorCard from '@/components/dashboard/tabs/infra/CollectorCard';
import ObjectStoreCard from '@/components/dashboard/tabs/infra/ObjectStoreCard';
import OpsTab from '@/components/dashboard/tabs/OpsTab';
import StorageTab from '@/components/dashboard/tabs/StorageTab';
import { COLLECTOR_LIMIT, OBJECT_STORE_LIMIT } from '@/lib/metricLimits';

const answers: Record<string, unknown> = {
  '/api/doctor': { ok: true, checks: [] },
  '/api/ops/daemon-status': { alive: true },
  '/api/storage/stats': { configured: true, backend_type: 'local-wal', total_chunks: 2 },
  '/api/storage/manifest-chain': { configured: true, entries: [] },
  '/api/infra/collector': { detected: true, stale: false, spool_lag: 0 },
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
