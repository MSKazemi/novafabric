/** A total since start is not a rate, and a value nobody reported is not 0. */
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

beforeEach(() => {
  collectorStatus.mockReset().mockResolvedValue({
    detected: true, collector_version: '1.2.3', spool_lag: null, events_per_sec: null,
    events_processed_total: 99000,
  });
});

describe.each([
  ['Infra collector card', () => <CollectorCard />],
  ['Storage tab collector section', () => <StorageTab />],
])('%s', (_name, view) => {
  it('labels the counter as a total', async () => {
    render(view());
    expect(await screen.findByText(/^Events processed \(total\):?$/)).toBeTruthy();
    expect(screen.getByText((99000).toLocaleString())).toBeTruthy();
  });

  it('shows a spool lag nobody reported as not available, never as 0', async () => {
    render(view());
    const label = await screen.findByText(/^Spool lag:?$/);
    expect(label.parentElement?.textContent).toMatch(/^Spool lag:?(N\/A|—)$/);
  });
});
