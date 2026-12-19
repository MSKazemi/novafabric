/** `/api/health` gives its detail only to a caller with a credential. */
import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', () => ({
  api: {
    getStats: () => new Promise(() => {}),
    listRuns: () => new Promise(() => {}),
    listEvidence: () => new Promise(() => {}),
  },
  getConnection: () => ({ token: 'tok', base: 'http://nova.test' }),
}));

import HomeTab from '@/components/dashboard/tabs/HomeTab';

const answer = (body: unknown) =>
  vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify(body)));

describe('HomeTab system health', () => {
  afterEach(() => vi.unstubAllGlobals());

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
