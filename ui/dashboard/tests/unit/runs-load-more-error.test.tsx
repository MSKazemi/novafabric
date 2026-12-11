/**
 * Runs tab: a failed "Load more" set the hook's error, but the tab showed that error only
 * when no list had loaded, so the click looked ignored and the loaded page read as all
 * there is. The tab now says the load failed, and a retried page that answers clears it.
 */
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const run = (id: string) => ({
  run_id: id, status: 'success', created_at: '2026-09-20T00:00:00Z', finished_at: null, duration_ms: 5,
  exit_code: 0, model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
  command: ['python'], novafabric_version: null, capsule_path: `/c/${id}`,
});

type Query = { cursor?: string; status?: string };
const nextPage = vi.fn();

// The list's first page has a cursor; a page asked with that cursor goes to nextPage.
// The failed-runs strip asks with a status, and gets nothing.
const searchRuns = vi.fn(async (q: Query) => {
  if (q.cursor) return nextPage(q);
  if (q.status) return { items: [], next_cursor: null, total_approx: 0 };
  return { items: [run('FIRST')], next_cursor: 'c1', total_approx: 100 };
});

vi.mock('@/lib/api', () => ({
  api: {
    searchRuns: (q: Query) => searchRuns(q),
    filterRuns: vi.fn(),
    getRun: vi.fn(),
    suggestFilterValues: async () => ({ dimension: '', values: [], truncated: false, since: '', until: '' }),
    // A valid empty summary: the strip reads `buckets`, which the API always sends.
    analyticsSummary: async () => ({
      buckets: [],
      totals: { run_count: 0, failed_count: 0, model_call_count: 0, tool_call_count: 0 },
      since: null,
      until: null,
      aggregate: { computable: true, value: {}, notes: { source: 'runs_cache' } },
    }),
  },
  FILTER_DIMENSIONS: ['status', 'model'],
  getConnection: () => ({ token: null, base: '' }),
  openManagedRunStream: () => ({ close: () => {} }),
  ServeApiError: class ServeApiError extends Error {},
}));

import RunsTab from '@/components/dashboard/tabs/RunsTab';
import { useRunSearch } from '@/components/dashboard/tabs/runs/useRunSearch';

const props = { search: '', statusFilter: 'all' as const, since: '', until: '', refreshTick: 0 };

beforeEach(() => {
  nextPage.mockReset();
  searchRuns.mockClear();
  window.history.replaceState({}, '', '/dashboard?tab=runs');
});

describe('useRunSearch loadMore error', () => {
  it('sets the error on a failed page and clears it when a retry answers', async () => {
    nextPage
      .mockRejectedValueOnce(new Error('502 Bad Gateway'))
      .mockResolvedValueOnce({ items: [run('SECOND')], next_cursor: null, total_approx: 100 });
    const { result } = renderHook(() => useRunSearch(props));
    await waitFor(() => expect(result.current.runs).toHaveLength(1));

    await act(async () => { await result.current.loadMore(); });
    expect(result.current.error).toBe('502 Bad Gateway');
    expect(result.current.runs).toHaveLength(1);

    await act(async () => { await result.current.loadMore(); });
    expect(result.current.error).toBeNull();
    expect(result.current.runs!.map((r) => r.run_id)).toEqual(['FIRST', 'SECOND']);
  });
});

describe('RunsTab load-more failure', () => {
  it('says the load failed instead of ignoring the click', async () => {
    nextPage.mockRejectedValueOnce(new Error('502 Bad Gateway'));
    render(<RunsTab onFlash={() => {}} refreshTick={0} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Load more' }));
    const alert = await screen.findByText(/Loading runs failed \(502 Bad Gateway\)/);
    expect(alert).toHaveAttribute('role', 'alert');
  });

  it('shows no warning while loads succeed', async () => {
    render(<RunsTab onFlash={() => {}} refreshTick={0} />);
    await screen.findByRole('button', { name: 'Load more' });
    expect(screen.queryByText(/Loading runs failed/)).toBeNull();
  });
});
