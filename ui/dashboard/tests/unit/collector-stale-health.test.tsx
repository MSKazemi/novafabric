/**
 * A health file of any age read as "Detected": a collector that stopped hours ago
 * looked like a running one.
 */
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const collectorStatus = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    collectorStatus: (...a: unknown[]) => collectorStatus(...a),
    storageStats: async () => ({ configured: false }),
    storageManifestChain: async () => ({ configured: false, entries: [] }),
  },
}));

import CollectorCard from '@/components/dashboard/tabs/infra/CollectorCard';
import StorageTab from '@/components/dashboard/tabs/StorageTab';

const report = (stale: boolean | null | undefined, age: number | null) => ({
  detected: true, collector_version: '1.2.3', spool_lag: 4, stale, age_seconds: age,
});

beforeEach(() => {
  collectorStatus.mockReset();
});

describe.each([
  ['Infra collector card', () => <CollectorCard />],
  ['Storage tab collector section', () => <StorageTab />],
])('%s freshness', (_name, view) => {
  it('says an old report is stale, not detected', async () => {
    collectorStatus.mockResolvedValue(report(true, 3 * 3600));
    render(view());
    expect(await screen.findByText(/Stale — last update 3 h ago/)).toBeTruthy();
    expect(screen.queryByText('Detected')).toBeNull();
  });

  it('does not call a fresh report stale', async () => {
    collectorStatus.mockResolvedValue(report(false, 2));
    render(view());
    expect(await screen.findByText('1.2.3')).toBeTruthy();
    expect(screen.queryByText(/Stale|Unknown/)).toBeNull();
  });

  it.each([
    ['cannot be told', null],
    ['is not reported', undefined],
  ])('says unknown, not detected, when freshness %s', async (_why, stale) => {
    collectorStatus.mockResolvedValue(report(stale, null));
    render(view());
    expect(await screen.findByText(/Unknown — the age of this report cannot be told/)).toBeTruthy();
    expect(screen.queryByText('Detected')).toBeNull();
  });
});
