/**
 * Review frontend-dashboard-14 — the Home tab showed a constant "0 violations" (green) and
 * "Registry OK" whatever the server state ("absent is not zero", ADR-0234).
 */
import { render, screen, waitFor, within } from '@testing-library/react';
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
import StatusPill from '@/components/ui/primitives/StatusPill';

const stats = {
  run_count: 3, failed_run_count: 0, passed_run_count: 3,
  asset_count: 1, pending_eval_count: 0, production_asset_count: 0,
};

describe('HomeTab status', () => {
  beforeEach(() => {
    getStats.mockReset();
    listEvidence.mockReset();
    listRuns.mockReset();
    listRuns.mockResolvedValue({ runs: [] });
    vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('offline'); }));
  });
  afterEach(() => vi.unstubAllGlobals());

  it('never shows a constant "0 violations" and counts unverified bundles instead', async () => {
    getStats.mockResolvedValue(stats);
    listEvidence.mockResolvedValue({
      total: 9, count: 9,
      bundles: [{ verified: true }, { verified: true }, { verified: false }],
    });
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => expect(screen.getByText('not verified')).toBeTruthy());
    expect(screen.queryByText('violations')).toBeNull();
    expect(screen.getByText('7')).toBeTruthy(); // total 9 - verified 2
  });

  it('counts unverified only among the bundles the server opened', async () => {
    getStats.mockResolvedValue(stats);
    listEvidence.mockResolvedValue({
      total: 450, count: 3, truncated: true,
      bundles: [{ verified: true }, { verified: true }, { verified: false }],
    });
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => expect(screen.getByText('not verified (newest 3)')).toBeTruthy());
    expect(screen.getByText('verified (newest 3)')).toBeTruthy();
    expect(screen.queryByText('448')).toBeNull();
  });

  it('says the registry is reachable only after the stats call answered', async () => {
    getStats.mockResolvedValue(stats);
    listEvidence.mockResolvedValue({ total: 0, count: 0, bundles: [] });
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => expect(screen.getByText('Registry reachable')).toBeTruthy());
    expect(screen.queryByText('Registry OK')).toBeNull();
  });

  it('does not claim a healthy registry when the stats call fails', async () => {
    getStats.mockRejectedValue(new Error('503 Service Unavailable'));
    listEvidence.mockResolvedValue({ total: 0, count: 0, bundles: [] });
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => expect(screen.getByText(/503 Service Unavailable/)).toBeTruthy());
    expect(screen.queryByText('Registry reachable')).toBeNull();
    expect(screen.queryByText('Registry OK')).toBeNull();
  });

  // #273: /api/stats counts by recorded status, so an incomplete capture with status
  // `success` is in its "passed" count; the header must not read "All runs passing".
  it('never says "All runs passing" and names recent incomplete captures', async () => {
    getStats.mockResolvedValue(stats);
    listEvidence.mockResolvedValue({ total: 0, count: 0, bundles: [] });
    listRuns.mockResolvedValue({
      runs: [{
        run_id: 'R-inc', status: 'success', created_at: null, finished_at: null, duration_ms: null,
        exit_code: 0, model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
        command: ['python', 'agent.py'], novafabric_version: null, capsule_path: '/c/R-inc',
        capture_incomplete: true,
      }],
    });
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => expect(screen.getByTestId('home-recent-incomplete')).toHaveTextContent('1 recent capture incomplete'));
    expect(screen.getByText('No failed runs')).toBeTruthy();
    expect(screen.queryByText('All runs passing')).toBeNull();
    expect(screen.getByText('recorded success')).toBeTruthy();
    expect(screen.getByText('capture incomplete')).toBeTruthy(); // the activity row
  });

  // The status says what the run recorded; only a failure takes the colour and the mark of one.
  it.each([
    ['success', 'success', 'success'],
    ['failure', 'failure', 'failure'],
    ['error', 'error', 'failure'],
    ['running', 'running', 'pending'],
    ['partial', 'partial', 'neutral'],
    ['aborted', 'aborted', 'neutral'],
    ['no_such_status', 'no_such_status', 'neutral'],
    [null, '—', 'neutral'],
  ])('draws a recent run with status %s as the Runs list does', async (status, word, tone) => {
    getStats.mockResolvedValue(stats);
    listEvidence.mockResolvedValue({ total: 0, count: 0, bundles: [] });
    listRuns.mockResolvedValue({ runs: [{ run_id: 'R-1', status, created_at: '2026-12-01T10:00:00Z', command: ['agent.py'] }] });
    render(<><HomeTab onNavigate={() => {}} /><StatusPill status={status} variant="dot" /></>);
    const row = (await screen.findByTitle('agent.py')).parentElement!;
    const chip = within(row).getByText(word);
    const token = { success: 'status-success', failure: 'status-failure', pending: 'status-pending', neutral: 'text-faint' }[tone];
    expect(chip.className).toContain(`text-[var(--color-${token})]`);
    expect(row.querySelector('svg')!.innerHTML).toBe(screen.getByRole('img', { name: /^Status:/ }).querySelector('svg')!.innerHTML);
    if (tone !== 'failure') expect(row.innerHTML).not.toContain('status-failure');
  });

  it('shows no incomplete pill when no recent run is flagged', async () => {
    getStats.mockResolvedValue(stats);
    listEvidence.mockResolvedValue({ total: 0, count: 0, bundles: [] });
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => expect(screen.getByText('No failed runs')).toBeTruthy());
    expect(screen.queryByTestId('home-recent-incomplete')).toBeNull();
  });
});
