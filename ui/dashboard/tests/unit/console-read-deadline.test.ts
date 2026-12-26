/**
 * A console read ends: a server that accepts it and never answers is reported after the shared
 * deadline, and the caller's own cancel still ends it at once.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api, SERVE_DEADLINE_MS } from '@/lib/api';
import { isAbortError } from '@/lib/abort';

/** A server that answers nothing; `fetch` rejects with the signal's reason, as the platform does. */
const silent = () => vi.fn((_url: string, init: RequestInit) => new Promise<Response>((_, reject) => {
  const signal = init.signal!;
  signal.addEventListener('abort', () => reject(signal.reason), { once: true });
}));

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.setItem('novafabric.serve-token', 'token');
  vi.stubGlobal('fetch', silent());
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('the deadline of a console read', () => {
  it('rejects with a timeout, which the views offer to retry', async () => {
    const read = api.consoleRead('session-list', {}).catch((e: unknown) => e);
    await vi.advanceTimersByTimeAsync(SERVE_DEADLINE_MS);
    expect(await read).toMatchObject({ name: 'TimeoutError' });
  });

  it('is still cancelled by its caller', async () => {
    const cancel = new AbortController();
    const read = api.consoleRead('session-list', {}, cancel.signal).catch((e: unknown) => e);
    cancel.abort();
    expect(isAbortError(await read)).toBe(true);
  });
});
