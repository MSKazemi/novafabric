/** `/api/health` gives its detail only to a caller with a credential. */
import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const probe = vi.hoisted(() => ({ refused: false }));
const stats = vi.hoisted(() => ({ get: (): Promise<unknown> => new Promise(() => {}) }));

vi.mock('@/lib/api', () => ({
  api: {
    getStats: () => stats.get(),
    listRuns: () => Promise.resolve({ runs: [] }),
    listEvidence: () => new Promise(() => {}),
  },
  signInRefused: async () => probe.refused,
  getConnection: () => ({ token: 'tok', base: 'http://nova.test' }),
}));

import HomeTab from '@/components/dashboard/tabs/HomeTab';

const answer = (body: unknown) =>
  vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify(body)));

describe('HomeTab system health', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    probe.refused = false;
    stats.get = () => new Promise(() => {});
  });

  const detail = {
    ok: true, version: '1', backend_type: 'sqlite', db_path: '~/registry.db',
    keystore_ok: true, opa_available: true, novaseal_configured: true, schema_version: '0.1.0',
  };
  const healthReads = (fetch: ReturnType<typeof answer>) =>
    fetch.mock.calls.filter(([u]) => u.endsWith('/api/health')).length;
  const home = (serverReachable: boolean) => <HomeTab onNavigate={() => {}} serverReachable={serverReachable} />;

  it('says the health is unknown while the server is unreachable, and reads it again after', async () => {
    const fetch = answer(detail);
    vi.stubGlobal('fetch', fetch);
    const view = render(home(true));
    await screen.findByText('Key store: found');

    view.rerender(home(false));
    expect(screen.queryAllByText(/Key store:|OPA:|NovaSeal:/)).toEqual([]);
    expect(screen.getByText(/The state of the key store, OPA and NovaSeal is unknown/)).toBeTruthy();

    view.rerender(home(true));
    await screen.findByText('Key store: found');
    expect(healthReads(fetch)).toBe(2);
  });

  it('does not read again after an outage when the server refuses the sign-in', async () => {
    const fetch = answer(detail);
    vi.stubGlobal('fetch', fetch);
    const view = render(home(true));
    await screen.findByText('Key store: found');
    probe.refused = true;
    view.rerender(home(false));
    view.rerender(home(true));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(healthReads(fetch)).toBe(1);
    expect(screen.queryByText(/Key store:/)).toBeNull();
  });

  it('shows no count or reachability as current while the server is unreachable', async () => {
    const fetch = answer(detail);
    const costReads = () => fetch.mock.calls.filter(([u]) => u.includes('/api/cost/report')).length;
    vi.stubGlobal('fetch', fetch);
    stats.get = () => Promise.resolve({
      run_count: 3, failed_run_count: 0, passed_run_count: 3, asset_count: 0,
      pending_eval_count: 0, production_asset_count: 0,
    });
    const view = render(home(true));
    await screen.findByText('Registry reachable');

    view.rerender(home(false));
    expect(screen.queryByText('Registry reachable')).toBeNull();
    expect(screen.getByText('Registry unreachable')).toBeTruthy();
    expect(screen.getByText('No failed runs (last known)')).toBeTruthy();
    expect(screen.getByText('7d spend (last known)')).toBeTruthy();

    view.rerender(home(true));
    await screen.findByText('No failed runs');
    await waitFor(() => expect(costReads()).toBe(2));
    expect(screen.getByText('7d spend')).toBeTruthy();
  });

  it('asks the connected server with its credential', async () => {
    const fetch = answer({
      ok: true, version: '1', backend_type: 'sqlite', db_path: '~/registry.db',
      keystore_ok: true, opa_available: true, novaseal_configured: true, schema_version: '0.1.0',
    });
    vi.stubGlobal('fetch', fetch);
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => expect(screen.getByText('~/registry.db')).toBeTruthy());
    const [url, init] = fetch.mock.calls.find(([u]) => u.endsWith('/api/health'))!;
    expect(url).toBe('http://nova.test/api/health');
    expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer tok');
  });

  it('survives an answer without the detail', async () => {
    const fetch = answer({ ok: true, version: '1' });
    vi.stubGlobal('fetch', fetch);
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.queryByText(/Key store:/)).toBeNull();
    expect(screen.getByText('System Health')).toBeTruthy();
  });
});
