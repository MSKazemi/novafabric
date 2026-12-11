/**
 * Holds tab: a failed reload kept the last list on screen with no sign of the
 * failure, so a hold released (or placed) a moment ago still looked active (or
 * missing) and invited a repeat. The tab now says the list is not current.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const listHolds = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    listHolds: (...a: unknown[]) => listHolds(...a),
    listAssets: vi.fn(async () => ({ assets: [] })),
    releaseHold: vi.fn(),
    createHold: vi.fn(),
  },
}));

import HoldsTab from '@/components/dashboard/tabs/HoldsTab';

const ONE_HOLD = {
  total_active: 1,
  registries: [{
    name: 'main',
    holds: [{
      hold_id: 'hold-77', registry: 'main', reason: 'litigation', duration_days: null,
      created_at: '2026-10-01T00:00:00', released_at: null,
    }],
  }],
};

beforeEach(() => {
  listHolds.mockReset();
});

describe('HoldsTab refresh failure', () => {
  it('shows no warning after a successful load', async () => {
    listHolds.mockResolvedValue(ONE_HOLD);
    render(<HoldsTab refreshTick={0} />);
    expect(await screen.findByText('hold-77')).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('says the list is stale when a reload fails after a good load', async () => {
    listHolds.mockResolvedValueOnce(ONE_HOLD).mockRejectedValueOnce(new Error('503 Service Unavailable'));
    render(<HoldsTab refreshTick={0} />);
    expect(await screen.findByText('hold-77')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'refresh' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('503 Service Unavailable');
    expect(alert.textContent).toContain('not be current');
    // The last list stays visible under the warning.
    expect(screen.getByText('hold-77')).toBeTruthy();
  });

  it('clears the warning when the next reload succeeds', async () => {
    listHolds
      .mockResolvedValueOnce(ONE_HOLD)
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce(ONE_HOLD);
    render(<HoldsTab refreshTick={0} />);
    await screen.findByText('hold-77');
    fireEvent.click(screen.getByRole('button', { name: 'refresh' }));
    await screen.findByRole('alert');
    fireEvent.click(screen.getByRole('button', { name: 'refresh' }));
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  });

  it('a first load that fails shows the error box, never "No active legal holds"', async () => {
    listHolds.mockRejectedValue(new Error('connection refused'));
    render(<HoldsTab refreshTick={0} />);
    expect(await screen.findByText(/connection refused/)).toBeTruthy();
    expect(screen.queryByText('No active legal holds')).toBeNull();
  });
});
