/**
 * The trace comparison compares span names, nesting and duration only. It read
 * "traces are structurally identical" under a comparison that found changed
 * calls, and also when spans were repeated or had a parent outside the trace.
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import DiffTab from '@/components/dashboard/tabs/DiffTab';
import TraceDiffGraph from '@/components/diff/TraceDiffGraph';

const { diffMock, getRunMock } = vi.hoisted(() => ({ diffMock: vi.fn(), getRunMock: vi.fn() }));
vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { diff: diffMock, listRuns: vi.fn().mockResolvedValue({ runs: [] }), getRun: getRunMock },
}));

const root = { span_id: 'r', name: 'agent', duration_ms: 100 };
const call = (id: string) => ({ span_id: id, parent_span_id: 'r', name: 'model', duration_ms: 60 });

const graph = (a: unknown[], b: unknown[]) =>
  render(<TraceDiffGraph runAId="RUN-A" runBId="RUN-B" traceA={a} traceB={b} />);

afterEach(() => {
  cleanup();
  sessionStorage.clear();
  window.history.replaceState({}, '', '/');
});

describe('TraceDiffGraph summary', () => {
  it('counts a repeated span that only one run has', () => {
    graph([root, call('1'), call('2')], [root, call('1')]);
    expect(screen.getByText('−1 removed')).toBeTruthy();
    expect(screen.queryByText(/no span added, removed or retimed/)).toBeNull();
  });

  it('compares a span whose parent is not in the trace', () => {
    const orphan = { span_id: 'o', parent_span_id: 'elsewhere', name: 'tool', duration_ms: 5 };
    graph([root, orphan], [root]);
    expect(screen.getByText('−1 removed')).toBeTruthy();
  });

  it('says so when spans cannot be placed in the tree', () => {
    const loop = [
      { span_id: 'x', parent_span_id: 'y', name: 'x' },
      { span_id: 'y', parent_span_id: 'x', name: 'y' },
    ];
    graph([root, ...loop], [root]);
    expect(screen.getByText(/2 spans could not be placed/)).toBeTruthy();
    expect(screen.queryByText(/no span added, removed or retimed/)).toBeNull();
  });

  it('claims only what it compared for two equal traces', () => {
    graph([root, call('1')], [root, call('1')]);
    expect(screen.getByText(/no span added, removed or retimed/)).toBeTruthy();
    expect(screen.queryByText(/identical/)).toBeNull();
  });
});

describe('Diff tab trace comparison', () => {
  async function open(hasChanges: boolean) {
    diffMock.mockResolvedValue({
      run_a_id: 'RUN-A',
      run_b_id: 'RUN-B',
      report: {
        run_a_id: 'RUN-A', run_b_id: 'RUN-B', env_changes: [], tool_call_pairs: [], output_changes: [],
        model_call_pairs: [{ changed: hasChanges, response_changed: hasChanges, model_call_id_a: 'MC-1', model_call_id_b: 'MC-1' }],
        first_divergence: null,
      },
      summary: { changed: hasChanges ? 1 : 0, added: 0, removed: 0 },
      has_changes: hasChanges,
    });
    getRunMock.mockImplementation(async (id: string) => ({
      run_id: id, trace: [root, call('1')], model_calls: [], tool_calls: [],
    }));
    render(<DiffTab initialIds={['RUN-A', 'RUN-B']} />);
    fireEvent.click(await screen.findByRole('button', { name: /Trace comparison/ }));
  }

  it('does not read as "the same" under a comparison that found changes', async () => {
    await open(true);
    expect(screen.queryByText(/identical/)).toBeNull();
    expect(screen.getByText(/The runs differ: see the comparison above/)).toBeTruthy();
  });

  it('adds no such note when the comparison found none', async () => {
    await open(false);
    expect(screen.queryByText(/The runs differ/)).toBeNull();
  });
});
