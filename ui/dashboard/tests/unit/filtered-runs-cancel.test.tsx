import { renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { useFilteredRuns } from '@/components/dashboard/tabs/runs/useFilteredRuns';

describe('useFilteredRuns cancellation', () => {
  it('aborts the request when the filter is replaced and when the view is left', () => {
    const signals: AbortSignal[] = [];
    const fetcher = vi.fn((_q: unknown, signal?: AbortSignal) => {
      signals.push(signal!);
      return new Promise<never>(() => {});
    });
    const { rerender, unmount } = renderHook(
      ({ filter }) =>
        useFilteredRuns({ filter, scope: 'node', since: '', until: '', refreshTick: 0, fetcher }),
      { initialProps: { filter: 'status:error' } },
    );
    rerender({ filter: 'status:ok' });
    expect(signals.map(s => s.aborted)).toEqual([true, false]);
    unmount();
    expect(signals[1].aborted).toBe(true);
  });
});
