/**
 * Issue #282 — the Runs list fed by the SSE stream stays bounded, stops paging
 * at its cap, and reloads after a reconnect before it is called live again.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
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

import { COST_SUMMARY_BATCH, costIdsToFetch, useRunSearch } from '@/components/dashboard/tabs/runs/useRunSearch';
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
  connected, reconnected, attempt: 0, retryInMs: null, waitingForNetwork: false,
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
    const { result, rerender } = renderHook((p: typeof props) => useRunSearch(p), { initialProps: props });
    await waitFor(() => expect(result.current.runs).toHaveLength(2));

    searchRuns.mockRejectedValueOnce(new ServeApiError(403, REASON));
    rerender({ ...props, refreshTick: 1 });
    await waitFor(() => expect(result.current.refusal).toBe(REASON));
    expect(result.current.runs).toBeNull();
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
