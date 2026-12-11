/**
 * #282 — useQuery / usePaginatedQuery cancel superseded requests and never
 * show a cancelled or superseded request as data or as an error.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { usePaginatedQuery } from '@/lib/usePaginatedQuery';
import { useQuery } from '@/lib/useQuery';

interface Deferred<T> {
  promise: Promise<T>;
  resolve: (v: T) => void;
  reject: (e: unknown) => void;
}

function deferred<T>(): Deferred<T> {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function abortError(): Error {
  const e = new Error('The operation was aborted.');
  e.name = 'AbortError';
  return e;
}

/** A read that rejects with an AbortError when its signal fires, like fetch. */
function abortable<T>(signal: AbortSignal, d: Deferred<T>): Promise<T> {
  signal.addEventListener('abort', () => d.reject(abortError()));
  return d.promise;
}

describe('useQuery abort + stale-response guard', () => {
  it('ignores a slow older response that lands after a newer one', async () => {
    const calls: Array<Deferred<string>> = [];
    const { result, rerender } = renderHook(
      ({ key }) =>
        useQuery(() => {
          const d = deferred<string>();
          calls.push(d);
          return d.promise; // deliberately ignores the signal
        }, [key]),
      { initialProps: { key: 'a' } },
    );
    rerender({ key: 'b' });
    expect(calls).toHaveLength(2);

    await act(async () => calls[1].resolve('new'));
    await waitFor(() => expect(result.current.data).toBe('new'));

    await act(async () => calls[0].resolve('old'));
    expect(result.current.data).toBe('new');
    expect(result.current.loading).toBe(false);
  });

  it('aborts the previous request when the key changes', async () => {
    const signals: AbortSignal[] = [];
    const { rerender } = renderHook(
      ({ key }) =>
        useQuery((signal) => {
          signals.push(signal);
          return abortable(signal, deferred<string>());
        }, [key]),
      { initialProps: { key: 'a' } },
    );
    rerender({ key: 'b' });
    expect(signals).toHaveLength(2);
    expect(signals[0].aborted).toBe(true);
    expect(signals[1].aborted).toBe(false);
  });

  it('aborts the in-flight request on unmount', () => {
    let seen: AbortSignal | undefined;
    const { unmount } = renderHook(() =>
      useQuery((signal) => {
        seen = signal;
        return abortable(signal, deferred<string>());
      }),
    );
    expect(seen?.aborted).toBe(false);
    unmount();
    expect(seen?.aborted).toBe(true);
  });

  it('does not show an aborted request as an error', async () => {
    const { result, rerender } = renderHook(
      ({ key }) =>
        useQuery((signal) => {
          if (key === 'a') return abortable(signal, deferred<string>());
          return Promise.resolve('b-data');
        }, [key]),
      { initialProps: { key: 'a' } },
    );
    rerender({ key: 'b' }); // aborts the first request; it rejects with AbortError
    await waitFor(() => expect(result.current.data).toBe('b-data'));
    expect(result.current.error).toBeNull();
    expect(result.current.refusal).toBeNull();
  });

  it('still reports a genuine failure of the current request', async () => {
    const { result } = renderHook(() => useQuery(async () => { throw new Error('boom'); }));
    await waitFor(() => expect(result.current.error).toBe('boom'));
  });
});

describe('usePaginatedQuery abort + stale-response guard', () => {
  it('ignores a slow first page from a superseded key', async () => {
    const calls: Array<Deferred<{ items: string[]; next_cursor: null }>> = [];
    const { result, rerender } = renderHook(
      ({ key }) =>
        usePaginatedQuery(
          {
            mode: 'cursor',
            fetch: () => {
              const d = deferred<{ items: string[]; next_cursor: null }>();
              calls.push(d);
              return d.promise;
            },
          },
          [key],
        ),
      { initialProps: { key: 'a' } },
    );
    rerender({ key: 'b' });
    await act(async () => calls[1].resolve({ items: ['new'], next_cursor: null }));
    await waitFor(() => expect(result.current.items).toEqual(['new']));
    await act(async () => calls[0].resolve({ items: ['old'], next_cursor: null }));
    expect(result.current.items).toEqual(['new']);
    expect(result.current.loading).toBe(false);
  });

  it('aborts on a changed key and on unmount, and an abort is not an error', async () => {
    const signals: AbortSignal[] = [];
    const { result, rerender, unmount } = renderHook(
      ({ key }) =>
        usePaginatedQuery(
          {
            mode: 'offset',
            pageSize: 2,
            fetch: (_offset, _limit, signal) => {
              signals.push(signal as AbortSignal);
              return abortable(signal as AbortSignal, deferred<{ items: number[]; total: number }>());
            },
          },
          [key],
        ),
      { initialProps: { key: 'a' } },
    );
    rerender({ key: 'b' });
    expect(signals[0].aborted).toBe(true);
    expect(signals[1].aborted).toBe(false);
    await act(async () => { await Promise.resolve(); });
    expect(result.current.error).toBeNull();
    unmount();
    expect(signals[1].aborted).toBe(true);
  });

  it('a loadMore superseded by reset does not append its late page', async () => {
    const pending: Array<Deferred<{ items: number[]; next_cursor: string | null }>> = [];
    let first = true;
    const { result } = renderHook(() =>
      usePaginatedQuery({
        mode: 'cursor',
        fetch: () => {
          if (first) { first = false; return Promise.resolve({ items: [1], next_cursor: 'c1' }); }
          const d = deferred<{ items: number[]; next_cursor: string | null }>();
          pending.push(d);
          return d.promise;
        },
      }),
    );
    await waitFor(() => expect(result.current.items).toEqual([1]));
    act(() => result.current.loadMore());
    act(() => result.current.reset());
    expect(pending).toHaveLength(2);
    await act(async () => pending[1].resolve({ items: [9], next_cursor: null }));
    await waitFor(() => expect(result.current.items).toEqual([9]));
    await act(async () => pending[0].resolve({ items: [2], next_cursor: null }));
    expect(result.current.items).toEqual([9]);
  });
});
