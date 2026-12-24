/**
 * A server that is still indexing its runs answers 503 with `Retry-After` and
 * `indexing: {done, total}`: the read is asked again and the user sees how far it is.
 */
import { act, render, renderHook, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import FilterBar from '@/components/dashboard/tabs/runs/FilterBar';
import { useFilteredRuns } from '@/components/dashboard/tabs/runs/useFilteredRuns';
import { api, ServeApiError, setConnection, type FilterRunsResult } from '@/lib/api';
import { BUSY_ATTEMPTS } from '@/lib/askWhenFree';
import { askIndexed, queryFailureText, waitingText } from '@/lib/queryFailure';

const indexing = (done: number, retryAfterS = 2) =>
  new ServeApiError(503, 'the query index is being built', retryAfterS, { indexing: { done, total: 10000 } });

describe('askIndexed', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  it('waits as long as the server says, shows how far it is, and then answers', async () => {
    const ask = vi.fn()
      .mockRejectedValueOnce(indexing(2000))
      .mockRejectedValueOnce(indexing(7000, 5))
      .mockResolvedValueOnce('answer');
    const shown: Array<string | null> = [];
    const answer = askIndexed(ask, () => true, text => shown.push(text));
    await vi.advanceTimersByTimeAsync(1999);
    expect(ask).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(ask).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(5000);
    await expect(answer).resolves.toBe('answer');
    expect(shown).toEqual([
      'Indexing 2,000 of 10,000 runs, retrying…',
      'Indexing 7,000 of 10,000 runs, retrying…',
      null,
    ]);
  });

  it('gives up after a bounded number of attempts', async () => {
    const ask = vi.fn().mockRejectedValue(indexing(2000, 1));
    const failed = askIndexed(ask, () => true, () => {}).catch(queryFailureText);
    await vi.advanceTimersByTimeAsync(BUSY_ATTEMPTS * 1000);
    expect(await failed).toMatch(/still indexing its runs \(2,000 of 10,000\)/);
    expect(ask).toHaveBeenCalledTimes(BUSY_ATTEMPTS);
  });

  it('says so in the runs filter, and then lists the runs', async () => {
    const found = { items: [], matched: 0 } as unknown as FilterRunsResult;
    const fetcher = vi.fn().mockRejectedValueOnce(indexing(2000)).mockResolvedValueOnce(found);
    const { result } = renderHook(() =>
      useFilteredRuns({ filter: 'status:error', scope: 'node', since: '', until: '', refreshTick: 0, fetcher }));
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(result.current).toMatchObject({
      loading: true, waiting: 'Indexing 2,000 of 10,000 runs, retrying…', error: null,
    });
    await act(() => vi.advanceTimersByTimeAsync(2000));
    expect(result.current).toMatchObject({ loading: false, waiting: null, result: found });
  });
});

describe('the words of a failed query', () => {
  it('keeps the advice of a 422 and hides raw error text', () => {
    const over = 'no figure was computed: 12,000 runs to read. Use a later `since`';
    expect(queryFailureText(new ServeApiError(422, over))).toBe(over);
    expect(queryFailureText(new ServeApiError(422, '[{"loc":["body","q"]}]'))).not.toContain('loc');
    expect(queryFailureText(new TypeError('Failed to fetch'))).not.toContain('Failed to fetch');
    expect(waitingText(new ServeApiError(503, 'busy', 1))).toBe('The server is busy, retrying…');
  });
});

describe('api.runQuery', () => {
  afterEach(() => { vi.unstubAllGlobals(); });

  it('passes on Retry-After and the progress of a refused POST', async () => {
    setConnection('tok', 'http://127.0.0.1:4321');
    vi.stubGlobal('fetch', vi.fn(async () => new Response(
      JSON.stringify({ detail: 'being built', indexing: { done: 1, total: 3 } }),
      { status: 503, headers: { 'Retry-After': '4' } },
    )));
    await expect(api.runQuery('{}')).rejects.toMatchObject({
      status: 503, retryAfterS: 4, body: { indexing: { done: 1, total: 3 } },
    });
  });
});

describe('filter suggestions', () => {
  it('say why the list is partial', async () => {
    const reason = 'the query index is still being built: 2,000 of 10,000 runs are in it; ask again';
    const suggest = vi.fn().mockResolvedValue({
      dimension: 'model', values: ['m1'], truncated: true, since: '', until: '', incomplete_reasons: [reason],
    });
    render(
      <FilterBar
        value="model:" onApply={() => {}} scope="node" onScopeChange={() => {}}
        result={null} loading={false} error={null} suggest={suggest}
      />,
    );
    act(() => screen.getByRole('combobox').focus());
    expect(await screen.findByText(`Partial list: ${reason}.`)).toBeInTheDocument();
  });
});
