/**
 * Issue #282 — every data-loading path follows one rule on HTTP 403: drop the
 * data it holds and show the server's reason in the shared refusal wording; a
 * later success restores it; network errors and 5xx keep the stale data.
 * This file: `useQuery`, `usePaginatedQuery` and the Runs-list freshness
 * reducer. The polled path is in resilient-polling.test.tsx, the Runs list in
 * run-search-live.test.tsx, the stream handshake in run-stream-refusal.test.ts.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ServeApiError } from '@/lib/api';
import { REFUSED_LABEL, describeFreshness, INITIAL_LIVE_TRACKER, isRefusal, livePhase, reduceLive, refusalText } from '@/lib/freshness';
import { describePollFreshness } from '@/lib/pollFreshness';
import { useQuery } from '@/lib/useQuery';
import { usePaginatedQuery, type CursorPage } from '@/lib/usePaginatedQuery';

const REASON = "scope 'read' required for GET /api/x; credential holds no recognised scope";

describe('isRefusal', () => {
  it('is true for a 403 only', () => {
    expect(isRefusal(new ServeApiError(403, 'no'))).toBe(true);
    expect(isRefusal(new ServeApiError(401, 'no'))).toBe(false);
    expect(isRefusal(new ServeApiError(503, 'no'))).toBe(false);
    expect(isRefusal(new ServeApiError(422, 'no'))).toBe(false);
    expect(isRefusal(new Error('403'))).toBe(false);
    expect(isRefusal({ status: 403 })).toBe(false); // not an Error
    // Any Error carrying status 403 counts, so a test double of ServeApiError works too.
    expect(isRefusal(Object.assign(new Error('x'), { status: 403 }))).toBe(true);
  });
});

describe('refusal wording', () => {
  it('names the reason and what the token could not read', () => {
    expect(refusalText('forbidden', 'alerts')).toBe(
      'Access refused (forbidden). What was shown before was cleared; ask for a token whose scope can read alerts.',
    );
    expect(refusalText('forbidden')).toMatch(/can read this panel\.$/);
  });

  it('is the same state word for polled panels and the live Runs list', () => {
    expect(describePollFreshness('refused', null, 0, 1000).label).toBe(REFUSED_LABEL);
    expect(describeFreshness('refused', null, 0).label).toBe(REFUSED_LABEL);
  });
});

describe('useQuery on 403', () => {
  it('clears the data, shows the refusal, and a later success restores it', async () => {
    let n = 0;
    const fn = () => {
      n += 1;
      if (n === 2) return Promise.reject(new ServeApiError(403, REASON));
      return Promise.resolve({ rows: n });
    };
    const { result } = renderHook(() => useQuery(fn, []));
    await waitFor(() => expect(result.current.data).toEqual({ rows: 1 }));
    expect(result.current.refusal).toBeNull();

    act(() => result.current.reload());
    await waitFor(() => expect(result.current.refusal).toBe(REASON));
    expect(result.current.data).toBeNull();
    expect(result.current.error).toBe(refusalText(REASON));

    act(() => result.current.reload());
    await waitFor(() => expect(result.current.data).toEqual({ rows: 3 }));
    expect(result.current.refusal).toBeNull();
    expect(result.current.error).toBeNull();
  });

  it('keeps the stale data on a 5xx or a network error, and says it is not a refusal', async () => {
    let n = 0;
    const fn = () => {
      n += 1;
      if (n === 2) return Promise.reject(new ServeApiError(503, 'unavailable'));
      if (n === 3) return Promise.reject(new TypeError('Failed to fetch'));
      return Promise.resolve({ rows: n });
    };
    const { result } = renderHook(() => useQuery(fn, []));
    await waitFor(() => expect(result.current.data).toEqual({ rows: 1 }));

    act(() => result.current.reload());
    await waitFor(() => expect(result.current.error).toBe('unavailable'));
    expect(result.current.data).toEqual({ rows: 1 });
    expect(result.current.refusal).toBeNull();

    act(() => result.current.reload());
    await waitFor(() => expect(result.current.error).toBe('Failed to fetch'));
    expect(result.current.data).toEqual({ rows: 1 });
    expect(result.current.refusal).toBeNull();
  });

  it('a failure after a refusal is reported as itself, not as a refusal', async () => {
    let n = 0;
    const fn = () => {
      n += 1;
      if (n === 1) return Promise.reject(new ServeApiError(403, REASON));
      return Promise.reject(new ServeApiError(500, 'boom'));
    };
    const { result } = renderHook(() => useQuery(fn, []));
    await waitFor(() => expect(result.current.refusal).toBe(REASON));
    act(() => result.current.reload());
    await waitFor(() => expect(result.current.error).toBe('boom'));
    expect(result.current.refusal).toBeNull();
    expect(result.current.data).toBeNull(); // cleared data comes back only with a success
  });
});

describe('usePaginatedQuery on 403', () => {
  const page = (ids: string[], next: string | null): CursorPage<string> => ({ items: ids, next_cursor: next, total: 10 });

  it('a refused page clears every page held; reset() restores the list', async () => {
    let n = 0;
    const fetch = async (cursor: string | null) => {
      n += 1;
      if (n === 1) return Promise.resolve(page(['a', 'b'], 'c1'));
      if (n === 2) {
        expect(cursor).toBe('c1');
        return Promise.reject(new ServeApiError(403, REASON));
      }
      return Promise.resolve(page(['a', 'b', 'c'], null));
    };
    const { result } = renderHook(() => usePaginatedQuery({ mode: 'cursor', fetch }, []));
    await waitFor(() => expect(result.current.items).toEqual(['a', 'b']));

    act(() => result.current.loadMore());
    await waitFor(() => expect(result.current.refusal).toBe(REASON));
    expect(result.current.items).toEqual([]);
    expect(result.current.total).toBeNull();
    expect(result.current.hasMore).toBe(false);
    expect(result.current.error).toBe(refusalText(REASON));

    act(() => result.current.reset());
    await waitFor(() => expect(result.current.items).toEqual(['a', 'b', 'c']));
    expect(result.current.refusal).toBeNull();
    expect(result.current.error).toBeNull();
  });

  it('a 5xx on a later page keeps the items already loaded', async () => {
    let n = 0;
    const fetch = () => {
      n += 1;
      if (n === 1) return Promise.resolve(page(['a', 'b'], 'c1'));
      return Promise.reject(new ServeApiError(502, 'bad gateway'));
    };
    const { result } = renderHook(() => usePaginatedQuery({ mode: 'cursor', fetch }, []));
    await waitFor(() => expect(result.current.items).toEqual(['a', 'b']));
    act(() => result.current.loadMore());
    await waitFor(() => expect(result.current.error).toBe('bad gateway'));
    expect(result.current.items).toEqual(['a', 'b']);
    expect(result.current.refusal).toBeNull();
  });

  it('a refused first page (offset mode) shows the refusal, not an empty list', async () => {
    const fetch = () => Promise.reject(new ServeApiError(403, REASON));
    const { result } = renderHook(() => usePaginatedQuery({ mode: 'offset', pageSize: 10, fetch }, []));
    await waitFor(() => expect(result.current.refusal).toBe(REASON));
    expect(result.current.items).toEqual([]);
    expect(result.current.loading).toBe(false);
  });
});

describe('Runs-list freshness on a refusal', () => {
  it('drops the "data from HH:MM" label and says access was refused', () => {
    let s = reduceLive(INITIAL_LIVE_TRACKER, { type: 'stream-open', at: 1 });
    s = reduceLive(s, { type: 'synced', at: 2 });
    expect(livePhase(s, 3)).toBe('live');
    s = reduceLive(s, { type: 'refused', at: 4 });
    expect(livePhase(s, 5)).toBe('refused');
    expect(s.currentAt).toBeNull();
    expect(describeFreshness(livePhase(s, 5), s.currentAt, 5).label).toBe(REFUSED_LABEL);
  });

  it('a stream-down while refused stays refused; a reload or an open clears it', () => {
    let s = reduceLive(INITIAL_LIVE_TRACKER, { type: 'refused', at: 1 });
    s = reduceLive(s, { type: 'stream-down', at: 2 });
    expect(livePhase(s, 3)).toBe('refused');
    expect(livePhase(reduceLive(s, { type: 'synced', at: 4 }), 5)).not.toBe('refused');
    expect(livePhase(reduceLive(s, { type: 'stream-open', at: 4, reconnected: true }), 5)).toBe('resyncing');
    expect(livePhase(reduceLive(s, { type: 'sync-failed', at: 4 }), 5)).not.toBe('refused');
  });

  it('offline wins over refused (the browser has no network at all)', () => {
    let s = reduceLive(INITIAL_LIVE_TRACKER, { type: 'refused', at: 1 });
    s = reduceLive(s, { type: 'browser-offline', at: 2 });
    expect(livePhase(s, 3)).toBe('offline');
  });
});
