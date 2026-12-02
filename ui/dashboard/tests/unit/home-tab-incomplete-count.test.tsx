/**
 * #273: `GET /api/stats` sends `incomplete_run_count` (runs whose capsule still carries
 * `metadata.capture_incomplete`, in the whole store). Home uses it when present and keeps
 * the recent-runs fallback for an older server that does not send it, or sends `null`
 * (a large store not yet checked in full): an unknown count is never shown as zero.
 */
import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const getStats = vi.fn();
const listEvidence = vi.fn();
const listRuns = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    getStats: (...a: unknown[]) => getStats(...a),
    listRuns: (...a: unknown[]) => listRuns(...a),
    listEvidence: (...a: unknown[]) => listEvidence(...a),
  },
  getConnection: () => ({ token: null, base: 'http://127.0.0.1:4321' }),
}));

import HomeTab from '@/components/dashboard/tabs/HomeTab';

const baseStats = {
  run_count: 5, failed_run_count: 0, passed_run_count: 5,
  asset_count: 1, pending_eval_count: 0, production_asset_count: 0,
};

const recentIncompleteRun = {
  run_id: 'R-inc', status: 'success', created_at: null, finished_at: null, duration_ms: null,
  exit_code: 0, model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
  command: ['python', 'agent.py'], novafabric_version: null, capsule_path: '/c/R-inc',
  capture_incomplete: true,
};

describe('HomeTab incomplete-capture count (#273)', () => {
  beforeEach(() => {
    getStats.mockReset();
    listEvidence.mockReset();
    listRuns.mockReset();
    listEvidence.mockResolvedValue({ total: 0, count: 0, bundles: [] });
    listRuns.mockResolvedValue({ runs: [recentIncompleteRun] });
    vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('offline'); }));
  });
  afterEach(() => vi.unstubAllGlobals());

  it('uses the server count for the whole store when present', async () => {
    getStats.mockResolvedValue({ ...baseStats, incomplete_run_count: 3 });
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => expect(screen.getByTestId('home-incomplete')).toHaveTextContent('3 captures incomplete'));
    // The store-wide pill replaces the recent-runs one, so the two never disagree.
    expect(screen.queryByTestId('home-recent-incomplete')).toBeNull();
    // The Debug card tile: its value sits just before its label.
    expect(screen.getByText('incomplete').previousElementSibling).toHaveTextContent('3');
    expect(screen.getByText('No failed runs')).toBeTruthy();
    expect(screen.queryByText('All runs passing')).toBeNull();
  });

  // The stats may be up to 30 s older than the run list: a newer flagged run still counts.
  it('never shows fewer than the recent runs flagged (stale stats: store 0, recent 1)', async () => {
    getStats.mockResolvedValue({ ...baseStats, incomplete_run_count: 0 });
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => expect(screen.getByTestId('home-incomplete')).toHaveTextContent('1 capture incomplete'));
    expect(screen.queryByTestId('home-recent-incomplete')).toBeNull();
    expect(screen.getByText('incomplete').previousElementSibling).toHaveTextContent('1');
  });

  it('shows no incomplete pill when the server counts zero and no recent run is flagged', async () => {
    getStats.mockResolvedValue({ ...baseStats, incomplete_run_count: 0 });
    listRuns.mockResolvedValue({ runs: [] });
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => expect(screen.getByText('No failed runs')).toBeTruthy());
    expect(screen.queryByTestId('home-incomplete')).toBeNull();
    expect(screen.queryByTestId('home-recent-incomplete')).toBeNull();
    expect(screen.getByText('incomplete').previousElementSibling).toHaveTextContent('0');
  });

  it('falls back to the recent runs when the field is absent (older server)', async () => {
    getStats.mockResolvedValue(baseStats);
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => expect(screen.getByTestId('home-recent-incomplete')).toHaveTextContent('1 recent capture incomplete'));
    expect(screen.queryByTestId('home-incomplete')).toBeNull();
    expect(screen.queryByText('incomplete')).toBeNull(); // no store-wide tile without a total
  });

  it('treats a null count as unknown, not zero', async () => {
    getStats.mockResolvedValue({ ...baseStats, incomplete_run_count: null });
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => expect(screen.getByTestId('home-recent-incomplete')).toHaveTextContent('1 recent capture incomplete'));
    expect(screen.queryByTestId('home-incomplete')).toBeNull();
    expect(screen.queryByText('incomplete')).toBeNull();
  });
});
