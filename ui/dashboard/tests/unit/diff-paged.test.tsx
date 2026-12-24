/**
 * A comparison longer than one page. The view shows its first pages only, says so,
 * and never lets a part stand for the whole: counts, verdict and first divergence
 * are the server's, and differences on pages not loaded are counted, not hidden.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import DiffTab, { adaptDiffReport } from '@/components/dashboard/tabs/DiffTab';
import AlignedDiffView from '@/components/diff/AlignedDiffView';
import { buildAlignedComparison, comparisonVerdict, describePart, notComparedNotice } from '@/components/diff/alignedComparison';
import { alignRuns, rowDiffers } from '@/components/diff/multiAlignment';
import { ServeApiError } from '@/lib/api';
import { DIFF_PAGE_ITEMS, joinDiffPages, joinRunPages, nextOffset } from '@/lib/diffPage';

const { diffMock, getRunMock } = vi.hoisted(() => ({ diffMock: vi.fn(), getRunMock: vi.fn() }));
vi.mock('@/lib/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { diff: diffMock, listRuns: vi.fn().mockResolvedValue({ runs: [] }), getRun: getRunMock },
}));

const P = DIFF_PAGE_ITEMS;
const MODELS = 2 * P + 10;
const TOOLS = 3;
/** One difference on each page of model calls, and one tool call. */
const CHANGED = [5, P + 7, 2 * P + 1];

interface Shape { models?: number; changed?: number[]; first?: number | null; notCompared?: number }

/** The server's answer for one page, as `GET /api/diff` slices it. */
function diffPage(a: string, b: string, offset = 0, { models = MODELS, changed = CHANGED, first = changed[0], notCompared = 0 }: Shape = {}) {
  const model = Array.from({ length: models }, (_, i) => ({
    changed: changed.includes(i), response_changed: changed.includes(i), model_call_id_a: `MC-${i}`, model_call_id_b: `MC-${i}`,
  })).slice(offset, offset + P);
  const tool = Array.from({ length: TOOLS }, (_, i) => ({
    changed: i === 1, result_changed: i === 1, tool_name: 'search', tool_call_id_a: `TC-${i}`, tool_call_id_b: `TC-${i}`,
  })).slice(offset, offset + P);
  return {
    run_a_id: a, run_b_id: b,
    report: {
      run_a_id: a, run_b_id: b, env_changes: [], output_changes: [], model_call_pairs: model, tool_call_pairs: tool,
      first_divergence: first == null ? null : {
        index: first, index_a: first, index_b: first, stream: 'model_calls', event_type: 'model_call', reason: 'changed',
        aspects: ['response'], record_id_a: `MC-${first}`, record_id_b: `MC-${first}`, timeline: 'per_stream',
      },
    },
    summary: { changed: changed.length + 1, added: 0, removed: 0 },
    sections: {
      environment: { changes: [] }, outputs: { changes: [] },
      model_calls: { aligned: models, changed: changed.length, added: 0, removed: 0, pairs: model },
      tool_calls: { aligned: TOOLS, changed: 1, added: 0, removed: 0, pairs: tool },
    },
    has_changes: true, complete: true, content_not_comparable: notCompared,
    skipped_malformed_lines: { a: { model_calls: 0, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } },
    page: { offset, limit: P, totals: { model_calls: models, tool_calls: TOOLS } },
  };
}

function runPage(id: string, { limit, offset = 0 }: { limit: number; offset?: number }, spans = 1) {
  const part = <T,>(n: number, of: (i: number) => T) => Array.from({ length: n }, (_, i) => of(i)).slice(offset, offset + limit);
  const at = (i: number) => new Date(Date.UTC(2027, 0, 1) + i * 1000).toISOString();
  return {
    run_id: id, capsule_path: '', manifest: {}, inputs: [], outputs: [], transport_model_calls: [], lineage: [], assets: [],
    trace: part(spans, i => ({ span_id: `S-${i}`, parent_span_id: null, name: `span ${i}`, duration_ms: 1, start_time: at(i), end_time: at(i) })),
    model_calls: part(MODELS, i => ({ model_call_id: `MC-${i}`, started_at: at(i), 'gen_ai.request.model': 'model-x' })),
    tool_calls: part(TOOLS, i => ({ tool_call_id: `TC-${i}`, tool_name: 'search', started_at: at(i) })),
    page: { offset, limit, totals: { trace: spans, model_calls: MODELS, transport_model_calls: 0, tool_calls: TOOLS, lineage: 0, assets: 0 } },
  };
}

function compare() {
  fireEvent.change(screen.getByLabelText('Run A'), { target: { value: 'RUN-A' } });
  fireEvent.change(screen.getByLabelText('Run B'), { target: { value: 'RUN-B' } });
  fireEvent.click(screen.getByRole('button', { name: 'Diff' }));
}
const notice = () => screen.findByTestId('comparison-part');
const next = () => screen.getByRole('button', { name: 'Next difference' });
const spoken = () => screen.getByTestId('difference-announcement');

beforeEach(() => {
  diffMock.mockReset().mockImplementation(async (a: string, b: string, offset?: number) => diffPage(a, b, offset));
  getRunMock.mockReset().mockImplementation(async (id: string, page: { limit: number; offset?: number }) => runPage(id, page));
  sessionStorage.clear();
  window.history.replaceState({}, '', '/');
});
afterEach(cleanup);

describe('joining pages', () => {
  it('adds the next page and knows where the one after starts', () => {
    const one = diffPage('A', 'B');
    expect(nextOffset(one, ['model_calls', 'tool_calls'])).toBe(P);
    const two = joinDiffPages(one, diffPage('A', 'B', P));
    expect(nextOffset(two, ['model_calls'])).toBe(2 * P);
    const all = joinDiffPages(two, diffPage('A', 'B', 2 * P));
    expect(nextOffset(all, ['model_calls', 'tool_calls'])).toBe(null);
    const rows = buildAlignedComparison(all).rows;
    expect(rows.model_calls).toHaveLength(MODELS);
    expect(rows.model_calls[MODELS - 1].idA).toBe(`MC-${MODELS - 1}`);
    expect(rows.tool_calls).toHaveLength(TOOLS);
  });

  it('refuses a page of another comparison, a page out of turn and an answer without pages', () => {
    const one = diffPage('A', 'B');
    expect(joinDiffPages(one, diffPage('A', 'B', P, { models: MODELS + 1 }))).toBe(null);
    expect(joinDiffPages(one, diffPage('A', 'B', P, { changed: [5, 6] }))).toBe(null);
    expect(joinDiffPages(one, diffPage('A', 'B', P, { first: P + 7 }))).toBe(null);
    expect(joinDiffPages(one, diffPage('A', 'B', 2 * P))).toBe(null);
    expect(joinDiffPages(one, { ...diffPage('A', 'B', P), page: undefined })).toBe(null);
    const run = runPage('A', { limit: P });
    expect(joinRunPages(run, runPage('A', { limit: P, offset: P }, 2))).toBe(null);
    expect(joinRunPages(run, runPage('A', { limit: P, offset: P }))?.model_calls).toHaveLength(2 * P);
  });
});

describe('what a part says of the whole', () => {
  it('counts differences and reads the verdict from the server, not from the loaded pairs', () => {
    const c = buildAlignedComparison(diffPage('A', 'B'));
    expect(c.differenceCount).toBe(4);
    expect(comparisonVerdict(c).label).toBe('4 differences');
    expect(describePart(c.part!)).toBe('First 2,000 of 4,010 model calls');
    const report = adaptDiffReport(diffPage('A', 'B', P));
    expect(report.sections.tool_calls.changed).toBe(1);
    expect(report.sections.tool_calls.pairs).toHaveLength(0);
  });

  it('tells a first divergence that is not loaded from one no id names', () => {
    const away = buildAlignedComparison(diffPage('A', 'B', 0, { changed: [P + 7] })).firstDivergence;
    expect(away).toMatchObject({ kind: 'found', rowKey: null, notLoaded: true });
    const here = buildAlignedComparison(diffPage('A', 'B')).firstDivergence;
    expect(here).toMatchObject({ kind: 'found', rowKey: 'model_calls-5' });
    expect('notLoaded' in here).toBe(false);
  });

  it('counts calls not compared that are not loaded', () => {
    const c = buildAlignedComparison(diffPage('A', 'B', 0, { notCompared: 3 }));
    expect(c.notComparedCount).toBe(3);
    expect(comparisonVerdict(c).label).toBe('4 differences · content not compared');
    expect(notComparedNotice([], 3)).toContain('The content of 3 call pairs could not be compared');
  });

  it('does not call a baseline call different because its pair is not loaded', () => {
    const part = buildAlignedComparison(diffPage('A', 'B', 0, { changed: [] }));
    const whole = buildAlignedComparison({ ...diffPage('A', 'C', P, { changed: [] }), page: undefined });
    const { rows } = alignRuns('model_calls', [part, whole]);
    const row = rows.find(r => r.id === `MC-${P}`)!;
    expect(row.cells[0]).toBe(null);
    expect(rowDiffers(row, [part, whole], 'model_calls')).toBe(false);
  });
});

describe('the Diff tab on a comparison in pages', () => {
  it('says how much is shown and that "Next difference" stops before the rest', async () => {
    render(<DiffTab />);
    compare();
    const text = await notice();
    expect(text).toHaveTextContent('First 2,000 of 4,010 model calls shown.');
    expect(text).toHaveTextContent('2 differences are in calls that are not loaded: “Next difference” does not reach them.');
    expect(diffMock).toHaveBeenCalledTimes(1);

    fireEvent.click(next());
    expect(spoken()).toHaveTextContent('Difference 1 of 2 shown: Model calls pair #5');
    fireEvent.click(next());
    expect(spoken()).toHaveTextContent('Tool calls pair #1');
    expect(spoken()).toHaveTextContent('This is the last one shown; 2 more are in calls that are not loaded.');
    expect(next()).toBeDisabled();
  });

  it('loads one page per request, keeps the place, and drops the notice with the last page', async () => {
    render(<DiffTab />);
    compare();
    fireEvent.click(within(await notice()).getByRole('button', { name: 'Load more' }));
    await waitFor(() => expect(spoken()).toHaveTextContent('First 4,000 of 4,010 model calls shown.'));
    expect(diffMock.mock.calls.map(c => c[2])).toEqual([undefined, P]);
    expect(getRunMock.mock.calls.map(c => [c[0], c[1].offset])).toEqual([
      ['RUN-A', undefined], ['RUN-B', undefined], ['RUN-A', P], ['RUN-B', P],
    ]);

    // On the tool call: the page adds a model call before it, and the step stays on the same pair.
    fireEvent.click(next()); fireEvent.click(next()); fireEvent.click(next());
    expect(spoken()).toHaveTextContent('Difference 3 of 3 shown: Tool calls pair #1');
    fireEvent.click(within(await notice()).getByRole('button', { name: 'Load more' }));
    await waitFor(() => expect(screen.queryByTestId('comparison-part')).toBeNull());
    await waitFor(() => expect(spoken()).toHaveTextContent('All calls shown.'));
    fireEvent.click(screen.getByRole('button', { name: 'Previous difference' }));
    expect(spoken()).toHaveTextContent(`Difference 3 of 4: Model calls pair #${2 * P + 1}`);
    expect(screen.getByTestId('pair-detail')).toHaveTextContent('model-x');
  });

  it('says that the first divergence is in the part not loaded, and finds it there', async () => {
    diffMock.mockImplementation(async (a: string, b: string, offset?: number) => diffPage(a, b, offset, { changed: [P + 7] }));
    render(<DiffTab />);
    compare();
    await notice();
    expect(screen.getByRole('group', { name: 'First divergence' })).toHaveTextContent('it is in the part that is not loaded');
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Go to first divergence' }));
    expect(spoken()).toHaveTextContent(`First divergence: Model calls pair #${P + 7}`);
  });

  it.each([
    ['a comparison', [5], 5],
    ['a further page', [P + 7], P + 7],
  ])('keeps a step taken as soon as %s is drawn', async (_, changed, index) => {
    diffMock.mockImplementation(async (a: string, b: string, offset?: number) => diffPage(a, b, offset, { changed }));
    render(<DiffTab />);
    // Clicks in the same task that draws the button, so before React's passive effects.
    const drawn = new MutationObserver(() => {
      const button = screen.queryByRole('button', { name: 'Go to first divergence' });
      if (!button) return;
      drawn.disconnect();
      button.click();
    });
    drawn.observe(document.body, { childList: true, subtree: true });
    try {
      compare();
      if (index >= P) fireEvent.click(within(await notice()).getByRole('button', { name: 'Load more' }));
      await waitFor(() => expect(spoken()).toHaveTextContent(`First divergence: Model calls pair #${index}`));
      // The step is where Previous and Next go on from.
      fireEvent.click(next());
      expect(spoken()).toHaveTextContent('Difference 2 of 2');
    } finally {
      drawn.disconnect();
    }
  });

  it('keeps what is shown when a page is refused, and does not join a changed run', async () => {
    render(<DiffTab />);
    compare();
    await notice();
    diffMock.mockRejectedValueOnce(new ServeApiError(413, 'Not compared: above the API limit.'));
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('above the API limit');
    expect(await notice()).toHaveTextContent('First 2,000 of 4,010');

    diffMock.mockImplementation(async (a: string, b: string, offset?: number) => diffPage(a, b, offset, { models: MODELS + 1 }));
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('A run changed since this comparison was read'));
    expect(await notice()).toHaveTextContent('First 2,000 of 4,010');
  });

  it('drops a page that arrives after another run was chosen', async () => {
    render(<DiffTab />);
    compare();
    await notice();
    let answer!: (value: unknown) => void;
    diffMock.mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }));
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }));
    fireEvent.change(screen.getByLabelText('Run B'), { target: { value: 'RUN-C' } });
    answer(diffPage('RUN-A', 'RUN-B', P));
    await new Promise(resolve => setTimeout(resolve, 0));
    expect(screen.queryByTestId('aligned-diff')).toBeNull();
  });

  it('compares no trace of which spans are missing until all are asked for', async () => {
    getRunMock.mockImplementation(async (id: string, page: { limit: number; offset?: number }) => runPage(id, page, 2 * P + 1));
    render(<DiffTab />);
    compare();
    fireEvent.click(await screen.findByRole('button', { name: /Trace comparison/ }));
    expect(screen.getByTestId('trace-part')).toHaveTextContent('run A has 2,000 of 4,001 spans loaded');
    expect(screen.queryByText(/no span added/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Load all spans and compare' }));
    expect(await screen.findByText('no span added, removed or retimed')).toBeInTheDocument();
    expect(diffMock).toHaveBeenCalledTimes(1);
  });

  it('shows no paging for a run that fits one page or a server that sends no pages', async () => {
    diffMock.mockImplementation(async (a: string, b: string) => ({ ...diffPage(a, b, 0, { models: 40, changed: [5] }), page: undefined }));
    getRunMock.mockImplementation(async (id: string) => ({ ...runPage(id, { limit: 40 }), page: undefined }));
    render(<DiffTab />);
    compare();
    await screen.findByTestId('aligned-diff');
    expect(screen.queryByTestId('comparison-part')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull();
  });

  it('says it beside several runs too, and loads their next pages', async () => {
    render(<DiffTab initialIds={['RUN-A', 'RUN-B', 'RUN-C']} />);
    await waitFor(() => expect(screen.getAllByText('4 differences')).toHaveLength(2));
    expect(await notice()).toHaveTextContent('run 2: First 2,000 of 4,010 model calls; run 3: First 2,000 of 4,010 model calls');
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }));
    await waitFor(() => expect(screen.getByTestId('comparison-part')).toHaveTextContent('run 3: First 4,000 of 4,010'));
    expect(diffMock.mock.calls.map(c => c[2])).toEqual([undefined, undefined, P, P]);
    fireEvent.click(screen.getByRole('button', { name: 'Show calls in time order' }));
    expect(await screen.findByTestId('timeline-part')).toHaveTextContent('Only part of the calls is loaded: 4003 are placed here');
  });

  it('keeps the focus and says so when the last page takes the button of several runs with it', async () => {
    render(<DiffTab initialIds={['RUN-A', 'RUN-B', 'RUN-C']} />);
    await waitFor(() => expect(screen.getAllByText('4 differences')).toHaveLength(2));
    expect(screen.getAllByText(/^Model calls, run [23]: 2 differences are in calls that are not loaded/)).toHaveLength(2);
    const button = screen.getByRole('button', { name: 'Load more' });
    button.focus();
    fireEvent.click(button);
    expect(await screen.findByText(/Only part of the calls is shown: run 2: First 4,000/)).toHaveAttribute('role', 'status');
    await waitFor(() => expect(button).toHaveTextContent('Load more'));
    expect(button).toHaveFocus();
    fireEvent.click(button);
    await waitFor(() => expect(screen.queryByTestId('comparison-part')).toBeNull());
    expect(screen.getByText(/All calls shown\./)).toHaveAttribute('role', 'status');
    await waitFor(() => expect(screen.getByText(/N-run comparison/)).toHaveFocus());
    expect(screen.queryByText(/are in calls that are not loaded/)).toBeNull();
  });

  it('leaves the focus on the button when the spans could not be read', async () => {
    getRunMock.mockImplementation(async (id: string, page: { limit: number; offset?: number }) => runPage(id, page, 2 * P + 1));
    render(<DiffTab />);
    compare();
    fireEvent.click(await screen.findByRole('button', { name: /Trace comparison/ }));
    const button = screen.getByRole('button', { name: 'Load all spans and compare' });
    getRunMock.mockRejectedValue(new ServeApiError(409, 'The run changed while it was read.'));
    button.focus();
    fireEvent.click(button);
    expect(await screen.findByRole('alert')).toHaveTextContent('The run changed while it was read.');
    expect(button).toHaveFocus();
  });

  it('keeps the focus when the missing records of the runs arrive', async () => {
    const small = { models: 40, changed: [5] };
    diffMock.mockImplementation(async (a: string, b: string) => diffPage(a, b, 0, small));
    render(<DiffTab />);
    compare();
    // Run A and run B hold more records than there are pairs loaded.
    const button = within(await notice()).getByRole('button', { name: 'Load more' });
    button.focus();
    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveTextContent('Load more'));
    fireEvent.click(button);
    await waitFor(() => expect(screen.queryByTestId('comparison-part')).toBeNull());
    await waitFor(() => expect(document.body).not.toHaveFocus());
    expect(document.activeElement).toContainElement(screen.getByTestId('aligned-diff'));
  });

  it('does not call a stream unchanged while calls that could not be compared are not loaded', () => {
    render(<AlignedDiffView raw={diffPage('A', 'B', 0, { changed: [], first: null, notCompared: 3 })} />);
    fireEvent.click(screen.getByRole('checkbox', { name: /only differences/i }));
    expect(screen.getByText('No difference among the calls shown; some calls that are not loaded could not be compared.')).toBeInTheDocument();
    expect(screen.queryByText('Every call in this stream is unchanged.')).toBeNull();
  });

  it('says in the time order that the first divergence is not loaded', async () => {
    diffMock.mockImplementation(async (a: string, b: string, offset?: number) => diffPage(a, b, offset, { changed: [P + 7] }));
    render(<DiffTab initialIds={['RUN-A', 'RUN-B', 'RUN-C']} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Show calls in time order' }));
    expect(await screen.findByText('Run 2: first divergence is a model call that is not loaded.')).toBeInTheDocument();
  });
});
