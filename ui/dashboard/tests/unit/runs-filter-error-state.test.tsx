/**
 * A filtered read that failed or has not answered says nothing about which runs
 * match, so the empty list must not claim that none do.
 */
import { act, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const run = {
  run_id: 'LISTED', status: 'success', created_at: '2026-09-20T00:00:00Z', finished_at: null, duration_ms: 5,
  exit_code: 0, model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
  command: ['python'], novafabric_version: null, capsule_path: '/c/LISTED',
};

const searchRuns = vi.fn();
const filterRuns = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    searchRuns: (...a: unknown[]) => searchRuns(...(a as [])),
    filterRuns: (...a: unknown[]) => filterRuns(...(a as [])),
    suggestFilterValues: async () => ({ dimension: '', values: [], truncated: false, since: '', until: '' }),
  },
  FILTER_DIMENSIONS: ['status', 'model'],
  getConnection: () => ({ token: null, base: '' }),
  openManagedRunStream: () => ({ close: () => {} }),
  ServeApiError: class ServeApiError extends Error {},
}));

import RunsTab from '@/components/dashboard/tabs/RunsTab';

const NONE_MATCH = 'No runs match the current filter.';
const NONE_YET = 'No capsules yet.';

async function show(listed: unknown[] = [run]) {
  searchRuns.mockResolvedValue({ items: listed, next_cursor: null, total_approx: listed.length });
  window.history.replaceState({}, '', '/dashboard?tab=runs&f=status%3Aerror');
  render(<RunsTab onFlash={() => {}} refreshTick={0} />);
  await screen.findByRole('combobox', { name: 'Filter runs' });
  await act(async () => {});
}

describe('the run list under a filter', () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it.each([['with runs loaded', [run]], ['with none loaded', []]])(
    'makes no claim after a failed read, %s', async (_name, listed) => {
      filterRuns.mockRejectedValue(Object.assign(new Error('index broken'), { status: 500 }));
      await show(listed);
      expect(await screen.findByRole('alert')).toHaveTextContent('index broken');
      expect(screen.queryByText(NONE_MATCH)).toBeNull();
      expect(screen.queryByText(NONE_YET)).toBeNull();
    });

  it('makes no claim before the answer', async () => {
    filterRuns.mockReturnValue(new Promise(() => {}));
    await show();
    expect(screen.queryByText(NONE_MATCH)).toBeNull();
  });

  it('says so when the server answers that none match', async () => {
    filterRuns.mockResolvedValue({
      filter: 'status:error', scope: 'node', where: '', cli_equivalent: 'nova query', matched: 0,
      truncated: false, complete: true, incomplete_reasons: [], since: '', until: '', items: [],
    });
    await show();
    expect(await screen.findByText(NONE_MATCH)).toBeInTheDocument();
  });
});
