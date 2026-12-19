/**
 * The trace comparison reads span names, nesting and duration. When it finds
 * nothing it says the comparison was limited; it is not a verdict on the runs.
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import DiffTab from '@/components/dashboard/tabs/DiffTab';
import AlignedDiffView from '@/components/diff/AlignedDiffView';
import TraceDiffGraph from '@/components/diff/TraceDiffGraph';

const { diffMock, getRunMock } = vi.hoisted(() => ({ diffMock: vi.fn(), getRunMock: vi.fn() }));
vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { diff: diffMock, listRuns: vi.fn().mockResolvedValue({ runs: [] }), getRun: getRunMock },
}));

const LIMITED = /Limited comparison: only span names, nesting and duration were compared/;
const NOTHING = /no span added, removed or retimed/;

const root = { span_id: 'r', name: 'agent', duration_ms: 100, status: 'ok' };
const tool = { span_id: 't', parent_span_id: 'r', name: 'tool', duration_ms: 5 };

const graph = (a: unknown[], b: unknown[], extra: { unreadLines?: number; runDiffers?: boolean } = {}) =>
  render(<TraceDiffGraph runAId="RUN-A" runBId="RUN-B" traceA={a} traceB={b} {...extra} />);

const response = {
  run_a_id: 'RUN-A',
  run_b_id: 'RUN-B',
  report: {
    run_a_id: 'RUN-A', run_b_id: 'RUN-B', env_changes: [], tool_call_pairs: [], output_changes: [],
    model_call_pairs: [{ changed: false, model_call_id_a: 'MC-1', model_call_id_b: 'MC-1' }],
    first_divergence: null,
  },
  has_changes: false,
  complete: true,
};

afterEach(() => {
  cleanup();
  sessionStorage.clear();
  window.history.replaceState({}, '', '/');
});

describe('a trace comparison that found nothing', () => {
  it.each([
    ['equal spans', [root], [root]],
    ['spans that differ only in what it does not read', [root], [{ ...root, status: 'error' }]],
  ])('says it was limited (%s)', (_name, a, b) => {
    const { container } = graph(a, b);
    expect(screen.getByText(LIMITED)).toBeTruthy();
    expect(container.textContent).not.toMatch(/identical|no differences/i);
  });

  it('has no "limited comparison" note when it found a difference', () => {
    graph([root], [root, tool]);
    expect(screen.getByText('+1 added')).toBeTruthy();
    expect(screen.queryByText(LIMITED)).toBeNull();
  });

  it('keeps the pointer to the run comparison when the runs differ', () => {
    graph([root], [root], { runDiffers: true });
    expect(screen.getByText(/The runs differ: see the comparison above/)).toBeTruthy();
  });

  it('does not claim nothing changed when trace lines could not be read', () => {
    graph([root], [root], { unreadLines: 2 });
    expect(screen.getByText(/2 trace lines could not be read and were not compared/)).toBeTruthy();
    expect(screen.queryByText(NOTHING)).toBeNull();
    expect(screen.getByText(LIMITED)).toBeTruthy();
  });

  it('says the lines were unreadable when no span is left', () => {
    graph([], [], { unreadLines: 1 });
    expect(screen.getByText(/1 trace line could not be read and was not compared/)).toBeTruthy();
    expect(screen.queryByText(/No trace data available/)).toBeNull();
  });
});

/** Wherever the view shows a result, it says that only these three things were compared. */
const SCOPE = /only span names, nesting and duration/;

describe('the scope of the trace comparison is always stated', () => {
  it.each([
    ['a span added', [root], [root, tool]],
    ['a span removed', [root, tool], [root]],
    ['a span retimed', [root], [{ ...root, duration_ms: 250 }]],
  ])('says so beside a result with %s', (_name, a, b) => {
    graph(a, b);
    expect(screen.getAllByText(SCOPE)).toHaveLength(1);
    expect(screen.getByText(/not what the spans contain/)).toBeTruthy();
  });

  it('says it once, not twice, when it found nothing', () => {
    graph([root], [root]);
    expect(screen.getAllByText(SCOPE)).toHaveLength(1);
  });

  it('says it once when the runs differ, in the note that points to the comparison', () => {
    graph([root], [root, tool], { runDiffers: true });
    expect(screen.getAllByText(SCOPE)).toHaveLength(1);
    expect(screen.getByText(/The runs differ: see the comparison above/)).toBeTruthy();
  });

  it('says it beside unreadable trace lines', () => {
    graph([root], [root, tool], { unreadLines: 1 });
    expect(screen.getAllByText(SCOPE)).toHaveLength(1);
  });
});

describe('Diff tab', () => {
  it('tells the trace comparison about unreadable trace lines', async () => {
    diffMock.mockResolvedValue(response);
    getRunMock.mockImplementation(async (id: string) => ({
      run_id: id, trace: [root], model_calls: [], tool_calls: [],
      ...(id === 'RUN-B' ? { unparsed_lines: { 'trace.jsonl': 3, 'tool-calls.jsonl': 9 } } : {}),
    }));
    render(<DiffTab initialIds={['RUN-A', 'RUN-B']} />);
    fireEvent.click(await screen.findByRole('button', { name: /Trace comparison/ }));
    expect(screen.getByText(/3 trace lines could not be read/)).toBeTruthy();
  });
});

describe('aligned view', () => {
  it('says trace spans are not part of its "No differences"', () => {
    const { container } = render(<AlignedDiffView raw={response} />);
    expect(container.textContent).toContain('No differences: the server found no changed');
    expect(container.textContent).toContain('Trace spans are not part of this comparison.');
  });
});
