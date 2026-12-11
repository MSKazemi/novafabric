/**
 * Infra tab → Collector card:
 * - any failed read (5xx, network) said "Collector status is not reported by this
 *   server", the message meant for an older server without the route (404);
 * - a failed poll after a good one kept "Detected" and its stats on screen with nothing
 *   saying the latest check had failed.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ServeApiError } from '@/lib/api';

const collectorStatus = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { collectorStatus: (...a: unknown[]) => collectorStatus(...a) },
}));

import CollectorCard from '@/components/dashboard/tabs/infra/CollectorCard';

const DETECTED = { detected: true, collector_version: '1.2.3', spool_lag: 0, source: '/tmp/h.json' };

beforeEach(() => {
  collectorStatus.mockReset();
});

describe('CollectorCard failed reads', () => {
  it('a 500 on the first read is a failed check, not "not reported by this server"', async () => {
    collectorStatus.mockRejectedValue(new ServeApiError(500, 'Internal Server Error'));
    render(<CollectorCard />);
    expect(await screen.findByText(/Could not read the collector status \(Internal Server Error\)/)).toBeTruthy();
    expect(screen.queryByText(/not reported by this server/)).toBeNull();
  });

  it('a 404 still means an older server that does not report it', async () => {
    collectorStatus.mockRejectedValue(new ServeApiError(404, 'Not Found'));
    render(<CollectorCard />);
    expect(await screen.findByText(/Collector status is not reported by this server/)).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('a failed check after a good one says the stats are from the last successful check', async () => {
    collectorStatus.mockResolvedValueOnce(DETECTED).mockRejectedValueOnce(new TypeError('Failed to fetch'));
    render(<CollectorCard />);
    expect(await screen.findByText('1.2.3')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByText(/The last check failed \(Failed to fetch\)/)).toBeTruthy();
    expect(screen.getByText('1.2.3')).toBeTruthy();
  });

  it('a good check after a failed one clears the message', async () => {
    collectorStatus
      .mockResolvedValueOnce(DETECTED)
      .mockRejectedValueOnce(new ServeApiError(503, 'Service Unavailable'))
      .mockResolvedValueOnce(DETECTED);
    render(<CollectorCard />);
    await screen.findByText('1.2.3');
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await screen.findByText(/The last check failed/);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh' })).not.toBeDisabled());
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(screen.queryByText(/The last check failed/)).toBeNull());
  });
});
