/**
 * A refresh that fails for any reason but a refusal keeps the last counts on Home.
 * They must read as last known, with no green mark, until a new answer arrives.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const getStats = vi.fn();
const listRuns = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    getStats: (...a: unknown[]) => getStats(...a),
    listRuns: (...a: unknown[]) => listRuns(...a),
    listEvidence: async () => ({ total: 0, count: 0, bundles: [] }),
  },
  getConnection: () => ({ token: null, base: 'http://127.0.0.1:4321' }),
}));

import HomeTab from '@/components/dashboard/tabs/HomeTab';

const stats = {
  run_count: 3, failed_run_count: 0, passed_run_count: 3, incomplete_run_count: 0,
  asset_count: 1, pending_eval_count: 0, production_asset_count: 1,
};

describe('HomeTab counts after a failed refresh', () => {
  beforeEach(() => {
    getStats.mockReset();
    listRuns.mockReset();
    listRuns.mockResolvedValue({ runs: [] });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('offline'); }));
  });
  afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

  it('reads them as last known, with no green mark, also while a retry is out', async () => {
    getStats.mockResolvedValueOnce(stats);
    const { container } = render(<HomeTab onNavigate={() => {}} />);
    await screen.findByText('No failed runs');
    expect(container.innerHTML).toContain('bg-[var(--color-status-success)]');

    getStats.mockRejectedValue(new Error('503 Service Unavailable'));
    await vi.advanceTimersByTimeAsync(30_000);
    await screen.findByText('Registry unreachable');

    const stale = () => {
      expect(screen.getByText('No failed runs (last known)')).toBeTruthy();
      expect(screen.getByText('No pending evals (last known)')).toBeTruthy();
      expect(screen.queryByText('No failed runs')).toBeNull();
      expect(screen.queryByText('No pending evals')).toBeNull();
      expect(screen.getByText('recorded success (last known)')).toBeTruthy();
      expect(screen.getByText('production (last known)')).toBeTruthy();
      expect(screen.queryByText('No runs yet.')).toBeNull();
      expect(container.innerHTML).not.toMatch(/(bg|text)-\[var\(--color-status-success\)\]/);
    };
    stale();

    getStats.mockReturnValue(new Promise(() => {}));
    fireEvent.click(screen.getByRole('button', { name: 'Retry loading status' }));
    stale();
  });

  it('reads them as current again after the next answer', async () => {
    getStats.mockResolvedValueOnce(stats);
    render(<HomeTab onNavigate={() => {}} />);
    await screen.findByText('No failed runs');
    getStats.mockRejectedValueOnce(new Error('503 Service Unavailable')).mockResolvedValue(stats);
    await vi.advanceTimersByTimeAsync(30_000);
    await screen.findByText('No failed runs (last known)');
    fireEvent.click(screen.getByRole('button', { name: 'Retry loading status' }));
    await waitFor(() => expect(screen.getByText('No failed runs')).toBeTruthy());
    expect(screen.queryByText(/last known/)).toBeNull();
  });
});
