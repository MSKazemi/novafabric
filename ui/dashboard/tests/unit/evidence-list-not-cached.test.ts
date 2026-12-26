/**
 * The server lets a browser keep the bundle list for 30 s. A bundle written inside that time
 * would stay hidden behind the older one's "Passed", also on "Check again", so the list is
 * always revalidated with the server (the ETag still saves the body).
 */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api, setConnection } from '@/lib/api';

beforeEach(() => setConnection('tok', 'http://serve.test'));
afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

it('asks the server again for the bundle list', async () => {
  const fetched = vi.fn(async (_url: string, _init?: RequestInit) =>
    new Response(JSON.stringify({ bundles: [], count: 0 }), { status: 200 }));
  vi.stubGlobal('fetch', fetched);
  await api.listEvidence();
  expect(fetched).toHaveBeenCalledTimes(1);
  expect(fetched.mock.calls[0]![0]).toBe('http://serve.test/api/evidence');
  expect(fetched.mock.calls[0]![1]?.cache).toBe('no-cache');
});
