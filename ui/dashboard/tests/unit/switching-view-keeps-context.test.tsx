/**
 * The layout and the starting view are views only. Changing either, with a run open that
 * the server refuses, keeps the address (tab, run, event), keeps the refusal, asks with
 * the same credential and reads nothing the refused run would have given.
 */
import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import DashboardApp from '@/components/dashboard/DashboardApp';
import { resetCapabilityStore } from '@/lib/featureGate';
import { resetServerVersionCache } from '@/lib/versionContract';

const RUNS = ['run-A', 'run-B'].map((run_id) => ({
  run_id, status: 'success', command: ['python', 'agent.py'], created_at: '2026-12-01T10:00:00Z',
}));
const ADDRESS = '?tab=runs&run=run-B&event=model-1';

let asked: { path: string; auth: string | null }[] = [];

beforeEach(() => {
  asked = [];
  window.history.replaceState({}, '', `/dashboard/${ADDRESS}`);
  localStorage.setItem('novafabric.serve-token', 'tok');
  localStorage.setItem('novafabric.serve-base', 'http://127.0.0.1:4321');
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), 'http://127.0.0.1:4321').pathname;
    asked.push({ path, auth: new Headers(init?.headers).get('authorization') });
    if (path.startsWith('/api/runs/run-B')) {
      return new Response(JSON.stringify({ detail: 'access denied' }), { status: 403 });
    }
    // The health check and the run list answer; every other read is "not there", which each
    // view says as such.
    const body = path === '/api/runs' ? { runs: RUNS, count: 2, total: 2 }
      : path === '/api/runs/search' ? { items: RUNS, next_cursor: null, total_approx: 2 }
      : path === '/api/health' ? { ok: true, version: '0.0.0' }
        : null;
    return new Response(JSON.stringify(body ?? { detail: 'not found' }), { status: body ? 200 : 404 });
  }));
  // jsdom has neither; the run stream and the system theme are not what is tested here.
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: false, media: query, addEventListener() {}, removeEventListener() {},
  }));
  vi.stubGlobal('EventSource', class { addEventListener() {} removeEventListener() {} close() {} });
});
afterEach(() => {
  cleanup();
  localStorage.clear();
  resetCapabilityStore();
  resetServerVersionCache();
  vi.unstubAllGlobals();
});

const address = () => Object.fromEntries(new URLSearchParams(window.location.search));
const refusal = () => screen.findByText(/^Refused: run detail/, {}, { timeout: 10_000 });

it('keeps the chosen run, the event and the refusal through every layout and starting view', { timeout: 60_000 }, async () => {
  const user = userEvent.setup();
  render(<DashboardApp />);
  await refusal();
  const before = address();
  expect(before).toEqual({ tab: 'runs', run: 'run-B', event: 'model-1' });

  await user.click(screen.getByRole('button', { name: /^Appearance/ }));
  for (const [group, choice] of [
    ['Navigation', 'Five areas'],
    ['Starting view', 'Evidence'],
    ['Starting view', 'Operations'],
    ['Starting view', 'Developer'],
    ['Navigation', 'Classic'],
  ]) {
    // The layout buttons stand under a heading, not in a named group.
    const scope = group === 'Starting view' ? within(screen.getByRole('group', { name: group })) : screen;
    const button = scope.getByRole('button', { name: choice });
    await user.click(button);
    expect(button, `${group}: ${choice}`).toHaveAttribute('aria-pressed', 'true');
    expect(address(), `${group}: ${choice}`).toEqual(before);
    expect(await refusal()).toBeInTheDocument();
  }

  // The health check is asked without a token; every read of runs uses the one the page had.
  expect(new Set(asked.filter((r) => r.path.startsWith('/api/runs')).map((r) => r.auth))).toEqual(new Set(['Bearer tok']));
  expect(asked.filter((r) => r.auth !== null && r.auth !== 'Bearer tok')).toEqual([]);
  // Nothing the refused run holds was asked for under another run's name.
  expect(asked.filter((r) => r.path.startsWith('/api/runs/run-A'))).toEqual([]);
});
