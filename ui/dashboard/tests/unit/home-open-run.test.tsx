/**
 * Home → Recent Activity opens exactly the chosen run.
 *
 * Acceptance criteria pinned here:
 * - Every recent row with a usable run ID has its own "Open" button, named by the
 *   run ID and what the row says about it, never by the command.
 * - Pointer, Enter and Space open that exact ID; "View all" still opens the list.
 * - A row without a usable run ID offers no button: nothing else is opened in its place.
 * - Back returns the focus to the button that was used, or to the section heading
 *   when a refresh no longer lists the run; focus the user placed elsewhere stays.
 */
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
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

const COMMAND = ['python', 'agent.py', '--api-key', 'sk-example'];
const run = (run_id: unknown, status: string, extra: Record<string, unknown> = {}) =>
  ({ run_id, status, command: COMMAND, created_at: '2026-12-01T10:00:00Z', ...extra });
const A = run('run-A', 'success');
const B = run('run-B', 'failure');

const openButton = (id: string) => screen.getByRole('button', { name: new RegExp(`^Open run ${id},`) });
const heading = () => screen.getByRole('heading', { name: 'Recent Activity' });
const homeState = () => (window.history.state as { novafabricHomeRun?: string } | null)?.novafabricHomeRun;

beforeEach(() => {
  window.history.replaceState({}, '', '/dashboard/');
  getStats.mockReset().mockResolvedValue({
    run_count: 2, failed_run_count: 1, passed_run_count: 1,
    asset_count: 0, pending_eval_count: 0, production_asset_count: 0,
  });
  listRuns.mockReset().mockResolvedValue({ runs: [A, B] });
  vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('offline'); }));
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function home(onOpenRun = vi.fn(), onNavigate = vi.fn()) {
  render(<HomeTab onNavigate={onNavigate} onOpenRun={onOpenRun} />);
  await screen.findByRole('button', { name: 'View all →' });
  await act(async () => {});
  return { onOpenRun, onNavigate };
}

describe('opening a recent run', () => {
  it('names each button by run ID and status, never by the command', async () => {
    await home();
    expect(openButton('run-A')).toHaveAccessibleName('Open run run-A, success');
    expect(openButton('run-B')).toHaveAccessibleName('Open run run-B, failure');
  });

  it('says when a capture is incomplete', async () => {
    listRuns.mockResolvedValue({ runs: [run('run-C', 'success', { capture_incomplete: true })] });
    await home();
    expect(openButton('run-C')).toHaveAccessibleName('Open run run-C, capture incomplete');
  });

  it.each([
    ['pointer', async () => userEvent.click(openButton('run-B'))],
    ['Enter', async () => { openButton('run-B').focus(); await userEvent.keyboard('{Enter}'); }],
    ['Space', async () => { openButton('run-B').focus(); await userEvent.keyboard(' '); }],
  ])('%s opens the second of two identical commands', async (_, use) => {
    const { onOpenRun, onNavigate } = await home();
    await use();
    expect(onOpenRun.mock.calls).toEqual([['run-B']]);
    expect(onNavigate).not.toHaveBeenCalled();
    expect(homeState()).toBe('run-B');
  });

  it('keeps View all as the way to the unfiltered list', async () => {
    const { onOpenRun, onNavigate } = await home();
    await userEvent.click(screen.getByRole('button', { name: 'View all →' }));
    expect(onNavigate.mock.calls).toEqual([['runs']]);
    expect(onOpenRun).not.toHaveBeenCalled();
  });

  it.each([
    ['missing', undefined],
    ['blank', '  '],
    ['a path', '../run-A'],
  ])('offers no button when the run ID is %s', async (_, id) => {
    listRuns.mockResolvedValue({ runs: [run(id, 'failure'), B] });
    await home();
    expect(screen.getAllByRole('button', { name: /^Open run / })).toHaveLength(1);
    expect(openButton('run-B')).toBeInTheDocument();
    expect(screen.getByText('no usable run ID')).toBeInTheDocument();
  });
});

describe('returning with Back', () => {
  const returningFrom = (id: string) =>
    window.history.replaceState({ novafabricHomeRun: id, other: 1 }, '', '/dashboard/');

  it('focuses the button of that run, wherever the refresh listed it', async () => {
    returningFrom('run-B');
    listRuns.mockResolvedValue({ runs: [B, A] });
    await home();
    await waitFor(() => expect(openButton('run-B')).toHaveFocus());
    // Used once: a later reload of this entry does not move the focus again.
    expect(window.history.state).toEqual({ other: 1 });
  });

  it('focuses the section heading when the run is no longer listed', async () => {
    returningFrom('run-gone');
    await home();
    await waitFor(() => expect(heading()).toHaveFocus());
  });

  it('focuses the section heading when the runs cannot be read', async () => {
    returningFrom('run-B');
    listRuns.mockRejectedValue(new Error('boom'));
    await home();
    await waitFor(() => expect(heading()).toHaveFocus());
  });

  it('leaves focus where the user put it', async () => {
    returningFrom('run-B');
    let answer: (v: unknown) => void = () => {};
    listRuns.mockReturnValue(new Promise((r) => { answer = r; }));
    render(<HomeTab onNavigate={() => {}} onOpenRun={() => {}} />);
    const elsewhere = screen.getByRole('button', { name: 'View all →' });
    elsewhere.focus();
    await act(async () => { answer({ runs: [A, B] }); });
    expect(within(heading().parentElement!).getByRole('button', { name: 'View all →' })).toHaveFocus();
  });

  it('moves to the heading when a poll removes the row that has focus', async () => {
    vi.useFakeTimers();
    render(<HomeTab onNavigate={() => {}} onOpenRun={() => {}} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    openButton('run-B').focus();
    listRuns.mockResolvedValue({ runs: [A] });
    await act(async () => { await vi.advanceTimersByTimeAsync(31_000); });
    expect(heading()).toHaveFocus();
  });

  it('keeps the focus on the row when a poll reorders the list', async () => {
    vi.useFakeTimers();
    render(<HomeTab onNavigate={() => {}} onOpenRun={() => {}} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    openButton('run-B').focus();
    listRuns.mockResolvedValue({ runs: [B, A] });
    await act(async () => { await vi.advanceTimersByTimeAsync(31_000); });
    expect(openButton('run-B')).toHaveFocus();
  });
});
