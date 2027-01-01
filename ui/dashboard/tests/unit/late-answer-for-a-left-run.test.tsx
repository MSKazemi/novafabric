/**
 * An answer that arrives for a run the reader has already left must not replace what the
 * open run shows. It used to overwrite the state, which then read as loading for good.
 */
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const run = (id: string) => ({
  run_id: id, status: 'success', created_at: '2026-09-20T00:00:00Z', finished_at: null,
  duration_ms: 5, exit_code: 0, model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
  command: ['python', id], novafabric_version: null, capsule_path: `/c/${id}`,
});
const refuse = new Map<string, (reason: Error) => void>();

vi.mock('@/lib/api', () => ({
  api: {
    searchRuns: async () => ({ items: ['A', 'B'].map(run), next_cursor: null, total_approx: 2 }),
    getRun: async (id: string) => ({
      run_id: id, capsule_path: `/c/${id}`, manifest: { run_id: id }, trace: [], model_calls: [],
      tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
    }),
    getRedactionProof: (id: string) => new Promise((_, reject) => { refuse.set(id, reject); }),
    suggestFilterValues: async () => ({ dimension: '', values: [], truncated: false, since: '', until: '' }),
  },
  FILTER_DIMENSIONS: ['status', 'model'],
  getConnection: () => ({ token: null, base: '' }),
  openManagedRunStream: () => ({ close: () => {} }),
  ServeApiError: class ServeApiError extends Error {},
}));

import RunsTab from '@/components/dashboard/tabs/RunsTab';

const row = (id: string) => document.querySelector<HTMLElement>(`[data-run-row="${id}"]`);

beforeEach(() => {
  refuse.clear();
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it('keeps the open run\'s answer when an earlier run answers late', async () => {
  window.history.pushState({}, '', '/dashboard?tab=runs&run=A&view=secrets');
  render(<RunsTab onFlash={() => {}} refreshTick={0} />);
  await waitFor(() => expect(refuse.has('A')).toBe(true));
  await waitFor(() => expect(row('B')).toBeTruthy());

  fireEvent.click(row('B')!);
  await waitFor(() => expect(refuse.has('B')).toBe(true));
  await act(async () => { refuse.get('B')!(new Error('proof of B failed')); });
  await screen.findByText(/proof of B failed/);

  await act(async () => { refuse.get('A')!(new Error('proof of A failed')); });
  expect(screen.getByText(/proof of B failed/)).toBeTruthy();
});
