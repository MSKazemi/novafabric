/**
 * The collector card reads one thing: a health file. Nothing in NovaFabric writes it and the
 * collector binary exports no metrics endpoint, so a card that says "install the binary" or
 * "live" misleads. It must say plainly that an external writer is needed.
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

const EXTERNAL = /nothing in NovaFabric writes (this|the) (health )?file/i;

beforeEach(() => {
  collectorStatus.mockReset();
});

describe('Infra collector card', () => {
  it('says an external writer is needed when no collector is detected', async () => {
    collectorStatus.mockResolvedValue({ detected: false });
    render(<CollectorCard />);
    expect(await screen.findByText('Collector not detected')).toBeTruthy();
    expect(screen.getByText(EXTERNAL)).toBeTruthy();
    expect(screen.getAllByText(/external writer/i).length).toBeGreaterThan(0);
  });

  it('does not offer installing the binary as the way to get a status', async () => {
    collectorStatus.mockResolvedValue({ detected: false });
    const { container } = render(<CollectorCard />);
    await screen.findByText('Collector not detected');
    expect(container.textContent).not.toMatch(/go install/);
    expect(container.textContent).not.toMatch(/Install the collector binary/);
  });

  it('names the keys the health file is read for', async () => {
    collectorStatus.mockResolvedValue({ detected: false });
    const { container } = render(<CollectorCard />);
    await screen.findByText('Collector not detected');
    for (const key of ['spool_lag', 'signing_p99_ms', 'events_per_sec', 'last_heartbeat', 'version']) {
      expect(container.textContent).toContain(key);
    }
  });

  it('keeps saying so when a status was read from the file', async () => {
    collectorStatus.mockResolvedValue({
      detected: true, stale: false, collector_version: '1.2.3', spool_lag: 0,
      source: '/home/u/.novafabric/collector-health.json',
    });
    render(<CollectorCard />);
    expect(await screen.findByText('1.2.3')).toBeTruthy();
    expect(screen.getByText(EXTERNAL)).toBeTruthy();
  });

  it('shows no events-processed counter, whatever the deprecated field holds', async () => {
    collectorStatus.mockResolvedValue({
      detected: true, stale: false, collector_version: '1.2.3', spool_lag: 0,
      events_processed_total: 99000,
    });
    const { container } = render(<CollectorCard />);
    expect(await screen.findByText('1.2.3')).toBeTruthy();
    expect(container.textContent).not.toMatch(/Events processed/);
    expect(container.textContent).not.toContain((99000).toLocaleString());
  });

  it('does not badge the card "live"', async () => {
    collectorStatus.mockResolvedValue({ detected: false });
    render(<CollectorCard />);
    await screen.findByText('Collector not detected');
    expect(screen.queryByText(/^live$/i)).toBeNull();
    expect(screen.getByText(/needs an external writer/i)).toBeTruthy();
  });
});

describe('Storage tab collector section', () => {
  it('says what a missing collector means', async () => {
    collectorStatus.mockResolvedValue({ detected: false });
    render(<StorageTab />);
    expect(await screen.findByText(EXTERNAL)).toBeTruthy();
  });
});
