/**
 * Three to five runs side by side (issue #270): the baseline's calls as rows, one
 * column per other run, each run's first divergence, and an address that follows
 * what is on screen. Every verdict is the server's two-run answer; calls are
 * matched across the answers by the baseline's record id, never by position.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import DiffTab from '@/components/dashboard/tabs/DiffTab';
import { parseRunIds } from '@/lib/diffUrlState';

const { diffMock } = vi.hoisted(() => ({ diffMock: vi.fn() }));
vi.mock('@/lib/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: {
    diff: diffMock,
    listRuns: vi.fn().mockResolvedValue({ runs: [] }),
    getRun: vi.fn().mockRejectedValue(new Error('not mocked')),
  },
}));

type Pair = Record<string, unknown>;
const same = (id: string): Pair => ({ changed: false, model_call_id_a: id, model_call_id_b: id });
const changed = (id: string): Pair => ({ ...same(id), changed: true, response_changed: true });
const added = (id: string): Pair => ({ added: true, model_call_id_b: id });
const tool = (extra: Pair): Pair => ({ tool_name: 'fetch', tool_call_id_a: 'TC-1', ...extra });
const divergedAt = (id: string) => ({
  index: 0, index_a: 0, index_b: 0, stream: 'model_calls', event_type: 'model_call', reason: 'changed',
  aspects: ['response'], record_id_a: id, record_id_b: id, timeline: 'per_stream',
});

function answer(models: Pair[], opts: { tools?: Pair[]; divergence?: unknown; skipped?: number } = {}) {
  const tools = opts.tools ?? [];
  return {
    report: {
      env_changes: [], output_changes: [], model_call_pairs: models, tool_call_pairs: tools,
      first_divergence: opts.divergence ?? null,
    },
    has_changes: [...models, ...tools].some(p => p.changed || p.added || p.removed),
    skipped_malformed_lines: { a: { model_calls: opts.skipped ?? 0 }, b: {} },
  };
}

/** One answer per compared run; an unlisted run is refused. */
function serve(byRun: Record<string, ReturnType<typeof answer>>) {
  diffMock.mockImplementation(async (_base: string, other: string) => {
    if (byRun[other]) return byRun[other];
    throw Object.assign(new Error('run not found'), { status: 404 });
  });
}

// ONE lists MC-2 first, as the engine does with span-matched calls.
const ONE = answer([changed('MC-2'), same('MC-1'), added('MC-9')], {
  tools: [tool({ removed: true })], divergence: divergedAt('MC-2'),
});
const TWO = answer([same('MC-1'), same('MC-2')], { tools: [tool({ changed: false, tool_call_id_b: 'TC-1' })] });

beforeEach(() => {
  diffMock.mockReset();
  sessionStorage.clear();
  window.history.replaceState({}, '', '/?run_ids=BASE,ONE,TWO');
});
afterEach(cleanup);

const region = () => screen.getByRole('region', { name: /^Aligned comparison of/ });
const rowOf = (name: RegExp) => within(region()).getByRole('rowheader', { name }).closest('tr') as HTMLElement;
const cellsOf = (name: RegExp) => within(rowOf(name)).getAllByRole('cell');
const params = () => new URLSearchParams(window.location.search);
const query = (link: HTMLElement) => Object.fromEntries(new URL(link.getAttribute('href') as string, 'http://x').searchParams);

async function shown(ids = ['BASE', 'ONE', 'TWO']) {
  render(<DiffTab initialIds={ids} />);
  await waitFor(() => expect(within(region()).queryAllByText('comparing…')).toHaveLength(0));
}

describe('the aligned table of several runs', () => {
  it('lines up each run against the baseline call it names, not its position', async () => {
    serve({ ONE, TWO });
    await shown();

    const [one, two] = cellsOf(/MC-2/);
    expect(one).toHaveTextContent('Changed');
    expect(one).toHaveTextContent('response');
    expect(one).toHaveTextContent('First divergence');
    expect(two).toHaveTextContent('Unchanged');
    expect(cellsOf(/MC-1/).map(c => c.textContent)).toEqual([
      expect.stringContaining('Unchanged'), expect.stringContaining('Unchanged'),
    ]);
    const [gone, kept] = cellsOf(/TC-1/);
    expect(gone).toHaveTextContent('Not in this run');
    expect(kept).toHaveTextContent('Unchanged');
    const [extra, none] = cellsOf(/^Only in this run: model calls/);
    expect(extra).toHaveTextContent('1 call');
    expect(none).toHaveTextContent('none');
  });

  it('gives each run its own first divergence, linked to that run\'s events', async () => {
    serve({ ONE, TWO });
    await shown();

    const [one, two] = cellsOf(/^First divergence$/);
    expect(one).toHaveTextContent('Step 0: model call changed (response)');
    const [base, other] = within(one).getAllByRole('link');
    expect(query(base)).toMatchObject({ run: 'BASE', event: 'model:MC-2' });
    expect(query(other)).toMatchObject({ run: 'ONE', event: 'model:MC-2' });
    expect(other).toHaveAccessibleName('MC-2: open in the events of run 2');
    expect(two).toHaveTextContent('none in model or tool calls');
  });

  it('claims nothing for a run whose comparison failed', async () => {
    serve({ ONE });
    await shown();

    expect(cellsOf(/^First divergence$/)[1]).toHaveTextContent('no comparison');
    for (const name of [/MC-1/, /MC-2/, /TC-1/, /^Only in this run: model calls/]) {
      expect(cellsOf(name)[1]).toHaveTextContent('no comparison');
      expect(cellsOf(name)[1]).not.toHaveTextContent('Unchanged');
    }
  });

  it('says a call is not listed, and that a comparison is incomplete, instead of unchanged', async () => {
    serve({ ONE, TWO: answer([same('MC-1')], { skipped: 1 }) });
    await shown();

    expect(cellsOf(/MC-2/)[1]).toHaveTextContent('Not listed');
    expect(within(region()).getByRole('columnheader', { name: /Run 2/ })).not.toHaveTextContent('Incomplete comparison');
    expect(within(region()).getByRole('columnheader', { name: /Run 3/ })).toHaveTextContent('Incomplete comparison');
  });

  it('leaves out calls no record id names, and counts them', async () => {
    serve({ ONE: answer([changed('DUP'), same('DUP'), same('MC-1')]), TWO: answer([same('MC-1')]) });
    await shown();

    expect(within(region()).queryByRole('rowheader', { name: /DUP/ })).toBeNull();
    expect(region()).toHaveTextContent(
      'Model calls, run 2: 2 pairs are not in the table, because no record id names one baseline call (1 differs or was not compared).',
    );
  });

  it('draws a bounded number of rows and can show only the differences', async () => {
    const many = Array.from({ length: 350 }, (_, i) => `MC-${i}`);
    serve({
      ONE: answer(many.map((id, i) => (i === 320 ? changed(id) : same(id)))),
      TWO: answer(many.map(same)),
    });
    await shown();

    const drawn = () => within(region()).queryAllByRole('rowheader', { name: /^#\d+/ }).length;
    expect(drawn()).toBe(300);
    expect(region()).toHaveTextContent('50 model call rows are not drawn (1 of them differs).');
    fireEvent.click(within(region()).getByRole('checkbox', { name: 'Only rows that differ' }));
    expect(drawn()).toBe(1);
    expect(cellsOf(/MC-320/)[0]).toHaveTextContent('Changed');
    fireEvent.click(within(region()).getByRole('checkbox', { name: 'Only rows that differ' }));
    fireEvent.click(within(region()).getByRole('button', { name: 'Show 50 more model call rows' }));
    expect(drawn()).toBe(350);
  });

  it('is shown for three to five runs only', async () => {
    serve({ ONE, TWO, THREE: TWO, FOUR: TWO, FIVE: TWO });
    render(<DiffTab initialIds={['BASE', 'ONE', 'TWO', 'THREE', 'FOUR', 'FIVE']} />);
    await waitFor(() => expect(document.querySelectorAll('[data-verdict]')).toHaveLength(5));

    expect(screen.queryByRole('region', { name: /^Aligned comparison of/ })).toBeNull();
    expect(screen.getByText('The aligned table holds up to 5 runs; all 6 are compared in the cards below.')).toBeInTheDocument();
  });
});

describe('the address of a several-run comparison', () => {
  it('holds the run ids and nothing else', async () => {
    serve({ ONE, TWO });
    await shown();
    expect([...params().keys()]).toEqual(['run_ids']);
  });

  it('becomes the pair when one column is opened', async () => {
    serve({ ONE, TWO });
    await shown();

    fireEvent.click(within(region()).getByRole('button', { name: 'Open pair: baseline and run 3' }));

    await screen.findByTestId('aligned-diff');
    expect(diffMock).toHaveBeenLastCalledWith('BASE', 'TWO');
    expect(Object.fromEntries(params())).toEqual({ run_a: 'BASE', run_b: 'TWO' });
    expect(screen.queryByRole('region', { name: /^Aligned comparison of/ })).toBeNull();
  });

  it('drops the run list on the way back to two runs', async () => {
    serve({ ONE, TWO });
    await shown();

    fireEvent.click(screen.getByRole('button', { name: '2-run mode' }));

    expect(Object.fromEntries(params())).toEqual({ run_a: 'BASE' });
    expect(screen.getByLabelText('Run A')).toHaveValue('BASE');
  });

  it('reads only usable run ids, each once', () => {
    expect(parseRunIds('?run_ids=A,B,,A,../x,C')).toEqual(['A', 'B', 'C']);
    expect(parseRunIds('?run_a=A')).toEqual([]);
  });
});
