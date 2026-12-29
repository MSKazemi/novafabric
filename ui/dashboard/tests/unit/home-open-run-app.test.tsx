/**
 * The app behind Home's "Open": the run is in the address as a history entry of
 * its own, focus goes to the view, Back comes home to the button, and "View all"
 * opens the list with no run chosen.
 */
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

vi.mock('@/components/dashboard/tabs/RunsTab', () => ({ default: () => <p>runs view</p> }));

import DashboardApp from '@/components/dashboard/DashboardApp';
import { resetCapabilityStore } from '@/lib/featureGate';
import { resetServerVersionCache } from '@/lib/versionContract';

const RUNS = ['run-A', 'run-B'].map((run_id) => ({
  run_id, status: run_id === 'run-B' ? 'failure' : 'success',
  command: ['python', 'agent.py'], created_at: '2026-12-01T10:00:00Z',
}));

beforeEach(() => {
  window.history.replaceState({}, '', '/dashboard/');
  localStorage.setItem('novafabric.serve-token', 'tok');
  localStorage.setItem('novafabric.serve-base', 'http://127.0.0.1:4321');
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const path = new URL(String(input), 'http://127.0.0.1:4321').pathname;
    const body = path === '/api/runs' ? { runs: RUNS, count: 2, total: 2 }
      : path === '/api/stats' ? { run_count: 2, failed_run_count: 1, passed_run_count: 1, asset_count: 0, pending_eval_count: 0, production_asset_count: 0 }
      : path === '/api/evidence' ? { total: 0, count: 0, bundles: [] }
      : { ok: true, version: '0.0.0' };
    return new Response(JSON.stringify(body), { status: 200 });
  }));
});
afterEach(() => {
  cleanup();
  localStorage.clear();
  resetCapabilityStore();
  resetServerVersionCache();
  vi.unstubAllGlobals();
});

const query = () => Object.fromEntries(new URLSearchParams(window.location.search));
const openB = () => screen.findByRole('button', { name: 'Open run run-B, failure' }, { timeout: 10_000 });

it('opens the chosen run, and Back returns to its button', { timeout: 30_000 }, async () => {
  render(<DashboardApp />);
  const button = await openB();
  const entries = window.history.length;

  await userEvent.click(button);
  expect(query()).toEqual({ tab: 'runs', run: 'run-B' });
  expect(window.history.length).toBe(entries + 1);
  await screen.findByText('runs view');
  expect(screen.getByRole('heading', { level: 1, name: 'Runs' })).toHaveFocus();

  await act(async () => { window.history.back(); });
  await waitFor(() => expect(query()).toEqual({}));
  await waitFor(async () => expect(await openB()).toHaveFocus());
});

it('opens the unfiltered list from View all', { timeout: 30_000 }, async () => {
  render(<DashboardApp />);
  await openB();
  await userEvent.click(screen.getByRole('button', { name: 'View all →' }));
  expect(query()).toEqual({ tab: 'runs' });
});
