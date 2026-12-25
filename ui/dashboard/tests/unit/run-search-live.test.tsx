/**
 * Issue #282 — the Runs list fed by the SSE stream stays bounded, stops paging
 * at its cap, and reloads after a reconnect before it is called live again.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ServeApiError, type RunStreamStatus, type RunSummary } from '@/lib/api';
import { refusalText } from '@/lib/freshness';

const searchRuns = vi.fn();
let pushRun: (r: RunSummary) => void = () => {};
let pushStatus: (connected: boolean, s: RunStreamStatus) => void = () => {};
let token: string | null = null;

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { searchRuns: (...a: unknown[]) => searchRuns(...a) },
  getConnection: () => ({ token, base: 'http://127.0.0.1:4321' }),
  openManagedRunStream: (
    onRun: (r: RunSummary) => void,
    onStatus?: (connected: boolean, s: RunStreamStatus) => void,
  ) => {
    pushRun = onRun;
    pushStatus = onStatus ?? (() => {});
    return { close: () => {} };
  },
}));

import { COST_SUMMARY_BATCH, LIVE_QUERY_SYNC_MS, costIdsToFetch, useRunSearch } from '@/components/dashboard/tabs/runs/useRunSearch';
import { LIVE_RUNS_MAX } from '@/lib/boundedList';
import { livePhase } from '@/lib/freshness';

const page = (ids: string[], cursor: string | null = null, total = ids.length) => ({
  items: ids.map((run_id) => ({ run_id })),
  next_cursor: cursor,
  total_approx: total,
});
const ids = (n: number, p: string) => Array.from({ length: n }, (_, i) => `${p}${i}`);
const props = { search: '', statusFilter: 'all' as const, since: '', until: '', refreshTick: 0 };
const status = (connected: boolean, reconnected = false): RunStreamStatus => ({
  connected, reconnected, attempt: 0, retryInMs: null,
});

describe('useRunSearch live list', () => {
  beforeEach(() => { searchRuns.mockReset(); token = null; });

  it('keeps at most LIVE_RUNS_MAX runs, dropping the oldest', async () => {
    searchRuns.mockResolvedValueOnce(page(ids(50, 'old'), 'c1', 10_000));
    const { result } = renderHook(() => useRunSearch(props));
    await waitFor(() => expect(result.current.runs).toHaveLength(50));

    act(() => {
      for (let i = 0; i < LIVE_RUNS_MAX + 20; i++) pushRun({ run_id: `new${i}` } as RunSummary);
    });
    const runs = result.current.runs!;
    expect(runs).toHaveLength(LIVE_RUNS_MAX);
    expect(runs[0].run_id).toBe(`new${LIVE_RUNS_MAX + 19}`);
    expect(runs.some((r) => r.run_id.startsWith('old'))).toBe(false);
    expect(result.current.capped).toBe(true);
    expect(result.current.listMax).toBe(LIVE_RUNS_MAX);
    expect(result.current.hasMore).toBe(false); // no paging past the cap
  });

  it('does not fetch another page once the cap is reached', async () => {
    searchRuns.mockResolvedValueOnce(page(ids(LIVE_RUNS_MAX, 'r'), 'c1', 10_000));
    const { result } = renderHook(() => useRunSearch(props));
    await waitFor(() => expect(result.current.capped).toBe(true));
    await act(async () => { await result.current.loadMore(); });
    expect(searchRuns).toHaveBeenCalledTimes(1);
  });

  it('cuts a loaded page that would overflow the cap', async () => {
    searchRuns
      .mockResolvedValueOnce(page(ids(LIVE_RUNS_MAX - 10, 'a'), 'c1', 10_000))
      .mockResolvedValueOnce(page(ids(50, 'b'), 'c2', 10_000));
    const { result } = renderHook(() => useRunSearch(props));
    await waitFor(() => expect(result.current.runs).toHaveLength(LIVE_RUNS_MAX - 10));
    await act(async () => { await result.current.loadMore(); });
    expect(result.current.runs).toHaveLength(LIVE_RUNS_MAX);
    expect(result.current.capped).toBe(true);
  });

  it('reloads after a reconnect and is not live until the reload lands', async () => {
    searchRuns.mockResolvedValueOnce(page(['r1']));
    const { result } = renderHook(() => useRunSearch(props));
    await waitFor(() => expect(result.current.runs).toHaveLength(1));
    act(() => pushStatus(true, status(true)));
    expect(livePhase(result.current.liveTracker, Date.now())).toBe('live');

    act(() => pushStatus(false, status(false)));
    expect(livePhase(result.current.liveTracker, Date.now())).toBe('reconnecting');

    let resolveResync!: (v: ReturnType<typeof page>) => void;
    searchRuns.mockReturnValueOnce(new Promise((res) => { resolveResync = res; }));
    act(() => pushStatus(true, status(true, true)));
    expect(searchRuns).toHaveBeenCalledTimes(2);
    expect(livePhase(result.current.liveTracker, Date.now())).toBe('resyncing');

    await act(async () => { resolveResync(page(['r2', 'r1'])); });
    await waitFor(() => expect(result.current.runs?.map((r) => r.run_id)).toEqual(['r2', 'r1']));
    expect(livePhase(result.current.liveTracker, Date.now())).toBe('live');
  });

  it('a failed reload leaves the list labelled stale, never live', async () => {
    searchRuns.mockResolvedValueOnce(page(['r1']));
    const { result } = renderHook(() => useRunSearch(props));
    await waitFor(() => expect(result.current.runs).toHaveLength(1));
    searchRuns.mockRejectedValueOnce(new Error('server unreachable'));
    await act(async () => { pushStatus(true, status(true, true)); });
    await waitFor(() => expect(livePhase(result.current.liveTracker, Date.now())).toBe('stale'));
    expect(result.current.runs).toHaveLength(1); // the old data stays visible, labelled
  });

  it('says why there are no live updates from an older server, and stops saying it on an open', async () => {
    searchRuns.mockResolvedValueOnce(page(['r1']));
    const { result } = renderHook(() => useRunSearch(props));
    await waitFor(() => expect(result.current.runs).toHaveLength(1));
    expect(result.current.liveNotice).toBeNull();
    act(() => pushStatus(false, { ...status(false), unsupported: true }));
    expect(result.current.liveNotice).toBe('Live updates need server >= 0.114.0');
    searchRuns.mockResolvedValueOnce(page(['r1']));
    await act(async () => { pushStatus(true, { ...status(true, true), unsupported: false }); });
    expect(result.current.liveNotice).toBeNull();
  });

  it('keeps the selected run when the cap would drop it', async () => {
    searchRuns.mockResolvedValueOnce(page(ids(LIVE_RUNS_MAX, 'old'), 'c1', 10_000));
    const oldest = `old${LIVE_RUNS_MAX - 1}`;
    const { result } = renderHook(() => useRunSearch({ ...props, selectedRunId: oldest }));
    await waitFor(() => expect(result.current.runs).toHaveLength(LIVE_RUNS_MAX));
    act(() => { for (let i = 0; i < 30; i++) pushRun({ run_id: `new${i}` } as RunSummary); });
    const runs = result.current.runs!;
    expect(runs).toHaveLength(LIVE_RUNS_MAX);
    expect(runs.some((r) => r.run_id === oldest)).toBe(true);
    expect(runs.some((r) => r.run_id === `old${LIVE_RUNS_MAX - 2}`)).toBe(false);
  });
});

describe('useRunSearch on a refusal (HTTP 403)', () => {
  beforeEach(() => { searchRuns.mockReset(); token = null; });
  const REASON = "scope 'read' required for GET /api/runs/search; credential holds no recognised scope";

  it('a refused reload clears the list and shows the refusal; the next success restores it', async () => {
    searchRuns.mockResolvedValueOnce(page(['r1', 'r2']));
    const onCountChange = vi.fn();
    const { result, rerender } = renderHook((p: typeof props) => useRunSearch({ ...p, onCountChange }), { initialProps: props });
    await waitFor(() => expect(result.current.runs).toHaveLength(2));

    searchRuns.mockRejectedValueOnce(new ServeApiError(403, REASON));
    rerender({ ...props, refreshTick: 1 });
    await waitFor(() => expect(result.current.refusal).toBe(REASON));
    expect(result.current.runs).toBeNull();
    expect(result.current.totalApprox).toBe(0);
    expect(onCountChange).toHaveBeenLastCalledWith(undefined); // the sidebar count goes too
    expect(result.current.error).toBe(refusalText(REASON, 'the runs list'));
    expect(livePhase(result.current.liveTracker, Date.now())).toBe('refused');

    searchRuns.mockResolvedValueOnce(page(['r3']));
    rerender({ ...props, refreshTick: 2 });
    await waitFor(() => expect(result.current.runs?.map((r) => r.run_id)).toEqual(['r3']));
    expect(result.current.refusal).toBeNull();
    expect(result.current.error).toBeNull();
    expect(livePhase(result.current.liveTracker, Date.now())).not.toBe('refused');
  });

  it('while refused, runs pushed by a stream still open are dropped; a successful reload lets them in again', async () => {
    searchRuns.mockResolvedValueOnce(page(['r1']));
    const counts: number[] = [];
    const { result, rerender } = renderHook((p: typeof props) => useRunSearch(p), {
      initialProps: { ...props, onCountChange: (n: number) => counts.push(n) },
    });
    await waitFor(() => expect(result.current.runs).toHaveLength(1));
    act(() => pushStatus(true, status(true))); // the stream is open (checked only at its handshake)

    searchRuns.mockRejectedValueOnce(new ServeApiError(403, REASON));
    rerender({ ...props, refreshTick: 1, onCountChange: (n: number) => counts.push(n) });
    await waitFor(() => expect(result.current.refusal).toBe(REASON));
    const countsBefore = counts.length;

    act(() => pushRun({ run_id: 'pushed-while-refused' } as RunSummary));
    expect(result.current.runs).toBeNull();
    expect(counts).toHaveLength(countsBefore); // no count bump either

    searchRuns.mockResolvedValueOnce(page(['r2']));
    rerender({ ...props, refreshTick: 2, onCountChange: (n: number) => counts.push(n) });
    await waitFor(() => expect(result.current.runs?.map((r) => r.run_id)).toEqual(['r2']));
    act(() => pushRun({ run_id: 'r3' } as RunSummary));
    expect(result.current.runs?.map((r) => r.run_id)).toEqual(['r3', 'r2']);
  });

  it('a 5xx reload keeps the list, labelled stale, and is not a refusal', async () => {
    searchRuns.mockResolvedValueOnce(page(['r1']));
    const { result, rerender } = renderHook((p: typeof props) => useRunSearch(p), { initialProps: props });
    await waitFor(() => expect(result.current.runs).toHaveLength(1));
    searchRuns.mockRejectedValueOnce(new ServeApiError(503, 'unavailable'));
    rerender({ ...props, refreshTick: 1 });
    await waitFor(() => expect(result.current.error).toBe('unavailable'));
    expect(result.current.runs).toHaveLength(1);
    expect(result.current.refusal).toBeNull();
  });

  it('a refused "Load more" page clears the whole list', async () => {
    searchRuns
      .mockResolvedValueOnce(page(['r1'], 'c1', 10))
      .mockRejectedValueOnce(new ServeApiError(403, REASON));
    const { result } = renderHook(() => useRunSearch(props));
    await waitFor(() => expect(result.current.runs).toHaveLength(1));
    await act(async () => { await result.current.loadMore(); });
    expect(result.current.runs).toBeNull();
    expect(result.current.refusal).toBe(REASON);
    expect(result.current.hasMore).toBe(false);
  });

  it('a refused stream handshake clears the list once; the next open reloads and restores it', async () => {
    searchRuns.mockResolvedValueOnce(page(['r1']));
    const { result } = renderHook(() => useRunSearch(props));
    await waitFor(() => expect(result.current.runs).toHaveLength(1));
    act(() => pushStatus(true, status(true)));

    act(() => pushStatus(false, status(false)));
    act(() => pushStatus(false, { ...status(false), refused: REASON }));
    expect(result.current.runs).toBeNull();
    expect(result.current.refusal).toBe(REASON);
    expect(result.current.error).toBe(refusalText(REASON, 'the runs list'));
    expect(livePhase(result.current.liveTracker, Date.now())).toBe('refused');

    // Later retries that are still refused do not re-clear a list restored meanwhile.
    searchRuns.mockResolvedValueOnce(page(['r2']));
    await act(async () => { await result.current.refresh(); });
    expect(result.current.runs).toHaveLength(1);
    act(() => pushStatus(false, { ...status(false), refused: REASON }));
    expect(result.current.runs).toHaveLength(1);

    // The stream opens again: the list reloads (no replay) and is restored.
    searchRuns.mockResolvedValueOnce(page(['r3', 'r2']));
    await act(async () => { pushStatus(true, { ...status(true, true), refused: null }); });
    await waitFor(() => expect(result.current.runs?.map((r) => r.run_id)).toEqual(['r3', 'r2']));
    expect(result.current.refusal).toBeNull();
    expect(livePhase(result.current.liveTracker, Date.now())).toBe('live');
  });
});

describe('per-run cost requests', () => {
  beforeEach(() => { searchRuns.mockReset(); token = null; });

  it('costIdsToFetch: unasked ids plus running runs only', () => {
    const runs = [
      { run_id: 'a', status: 'success' },
      { run_id: 'b', status: 'running' },
      { run_id: 'c', status: 'failure' },
    ];
    expect(costIdsToFetch(runs, new Set())).toEqual(['a', 'b', 'c']);
    expect(costIdsToFetch(runs, new Set(['a', 'b', 'c']))).toEqual(['b']);
  });

  it('asks in batches the server accepts and does not re-ask finished runs', async () => {
    token = 't';
    const fetchMock = vi.fn(async () => ({ ok: true, json: async () => ({ costs: {} }) }));
    vi.stubGlobal('fetch', fetchMock);
    try {
      searchRuns.mockResolvedValueOnce(page(ids(250, 'r'), 'c1', 1000));
      const { result } = renderHook(() => useRunSearch(props));
      await waitFor(() => expect(result.current.runs).toHaveLength(250));
      await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
      for (const [url] of fetchMock.mock.calls as unknown as [string][]) {
        const idsParam = new URL(url).searchParams.get('run_ids') ?? '';
        expect(idsParam.split(',').length).toBeLessThanOrEqual(COST_SUMMARY_BATCH);
      }
      await act(async () => { await new Promise((r) => setTimeout(r, 0)); }); // let the answers land
      act(() => pushRun({ run_id: 'fresh', status: 'success' } as RunSummary));
      await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(4));
      const lastUrl = (fetchMock.mock.calls[3] as unknown as [string])[0];
      expect(new URL(lastUrl).searchParams.get('run_ids')).toBe('fresh');
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('useRunSearch live stream while a search or filter is applied', () => {
  const filtered: Parameters<typeof useRunSearch>[0] = { ...props, statusFilter: 'failure' };
  const push = (run_id: string) => pushRun({ run_id, status: 'success' } as RunSummary);
  const tick = () => act(async () => { await vi.advanceTimersByTimeAsync(LIVE_QUERY_SYNC_MS); });
  const shown = (r: { current: { runs: RunSummary[] | null } }) => r.current.runs?.map((x) => x.run_id);
  const mount = async (p = filtered) => {
    const hook = renderHook((q: Parameters<typeof useRunSearch>[0]) => useRunSearch(q), { initialProps: p });
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    return hook;
  };

  beforeEach(() => { searchRuns.mockReset(); token = null; vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  it.each([
    ['status', { statusFilter: 'failure' as const }],
    ['search', { search: 'train.py' }],
    ['since', { since: '2026-01-01' }],
    ['until', { until: '2026-01-01' }],
  ])('does not show a pushed run the server does not match (%s)', async (_name, over) => {
    searchRuns.mockResolvedValue(page(['f1']));
    const { result } = await mount({ ...props, ...over });
    act(() => push('ok1'));
    expect(shown(result)).toEqual(['f1']);
    await tick();
    expect(shown(result)).toEqual(['f1']);
    expect(searchRuns).toHaveBeenCalledTimes(2);
    expect(searchRuns.mock.calls[1][0]).toEqual(searchRuns.mock.calls[0][0]);
  });

  it('adds matching new runs from one query per burst and keeps the loaded pages', async () => {
    searchRuns
      .mockResolvedValueOnce(page(['f2'], 'c1', 3))
      .mockResolvedValueOnce(page(['f1'], 'c2', 3))
      .mockResolvedValueOnce(page(['f4', 'f3', 'f2'], 'c9', 5));
    const onCountChange = vi.fn();
    const { result } = await mount({ ...filtered, onCountChange });
    await act(async () => { await result.current.loadMore(); });
    act(() => { push('f3'); push('f4'); push('ok1'); });
    await tick();
    expect(searchRuns).toHaveBeenCalledTimes(3);
    expect(shown(result)).toEqual(['f4', 'f3', 'f2', 'f1']);
    expect(result.current.totalApprox).toBe(5);
    expect(onCountChange).toHaveBeenLastCalledWith(5);
    expect(result.current.hasMore).toBe(true);
  });

  it('reloads when more runs matched than one page holds, rather than leaving a gap', async () => {
    searchRuns
      .mockResolvedValueOnce(page(['f1'], null, 1))
      .mockResolvedValue(page(['f9', 'f8'], 'c1', 80));
    const { result } = await mount();
    act(() => push('f9'));
    await tick();
    expect(searchRuns).toHaveBeenCalledTimes(3);
    expect(shown(result)).toEqual(['f9', 'f8']);
    expect(result.current.hasMore).toBe(true);
  });

  it('drops the answer if the filter changed while it was in flight', async () => {
    let late!: (v: ReturnType<typeof page>) => void;
    searchRuns
      .mockResolvedValueOnce(page(['f1']))
      .mockReturnValueOnce(new Promise((res) => { late = res; }))
      .mockResolvedValueOnce(page(['s1']));
    const { result, rerender } = await mount();
    act(() => push('f2'));
    await tick();
    rerender({ ...props, statusFilter: 'success' as const });
    await act(async () => { late(page(['f2', 'f1'])); await vi.advanceTimersByTimeAsync(0); });
    expect(shown(result)).toEqual(['s1']);
  });

  it('asks again for runs pushed while a query was in flight', async () => {
    let first!: (v: ReturnType<typeof page>) => void;
    searchRuns
      .mockResolvedValueOnce(page(['f1']))
      .mockReturnValueOnce(new Promise((res) => { first = res; }))
      .mockResolvedValueOnce(page(['f3', 'f2', 'f1']));
    const { result } = await mount();
    act(() => push('f2'));
    await tick();
    act(() => push('f3'));
    await tick();
    expect(searchRuns).toHaveBeenCalledTimes(2); // never two at once
    await act(async () => { first(page(['f2', 'f1'])); await vi.advanceTimersByTimeAsync(0); });
    await tick();
    expect(shown(result)).toEqual(['f3', 'f2', 'f1']);
  });

  it('is current only once the query answers, and again after a failed one', async () => {
    searchRuns
      .mockResolvedValueOnce(page(['f1']))
      .mockRejectedValueOnce(new Error('server unreachable'))
      .mockResolvedValueOnce(page(['f3', 'f1']));
    const { result } = await mount();
    act(() => pushStatus(true, status(true)));
    const loaded = result.current.liveTracker.currentAt;
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    act(() => push('f2'));
    expect(result.current.liveTracker.currentAt).toBe(loaded);
    await tick();
    expect(livePhase(result.current.liveTracker, Date.now())).toBe('stale');
    act(() => push('f3'));
    await tick();
    expect(livePhase(result.current.liveTracker, Date.now())).toBe('live');
    expect(result.current.liveTracker.currentAt).toBeGreaterThan(loaded!);
  });

  it('a refused query clears the list', async () => {
    searchRuns
      .mockResolvedValueOnce(page(['f1']))
      .mockRejectedValueOnce(new ServeApiError(403, 'scope revoked'));
    const { result } = await mount();
    act(() => push('f2'));
    await tick();
    expect(result.current.runs).toBeNull();
    expect(result.current.refusal).toBe('scope revoked');
  });
});
