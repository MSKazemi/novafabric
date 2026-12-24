/**
 * Model and tool calls of the baseline in one time order (issue #270): the
 * order the per-stream tables cannot show, with each compared run's verdict
 * beside each call and its first divergence named.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import DiffTab from '@/components/dashboard/tabs/DiffTab';
import AlignedDiffView from '@/components/diff/AlignedDiffView';

const { diffMock, getRunMock } = vi.hoisted(() => ({ diffMock: vi.fn(), getRunMock: vi.fn() }));
vi.mock('@/lib/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { diff: diffMock, listRuns: vi.fn().mockResolvedValue({ runs: [] }), getRun: getRunMock },
}));

beforeEach(() => {
  diffMock.mockReset();
  getRunMock.mockReset();
  sessionStorage.clear();
  window.history.replaceState({}, '', '/');
});
afterEach(cleanup);

type Pair = Record<string, unknown>;
const same = (id: string): Pair => ({ changed: false, model_call_id_a: id, model_call_id_b: id });
const changed = (id: string): Pair => ({ ...same(id), changed: true, response_changed: true });
const TOOL: Pair = { changed: false, tool_name: 'fetch', tool_call_id_a: 'TC-1', tool_call_id_b: 'TC-1' };
const divergedAt = (id: string) => ({
  index: 2, index_a: 2, index_b: 2, stream: 'model_calls', event_type: 'model_call', reason: 'changed',
  aspects: ['response'], record_id_a: id, record_id_b: id, timeline: 'started_at',
});

function answer(models: Pair[], opts: { tools?: Pair[]; divergence?: unknown } = {}) {
  const tools = opts.tools ?? [TOOL];
  return {
    run_a_id: 'BASE',
    run_b_id: 'ONE',
    report: {
      env_changes: [], output_changes: [], model_call_pairs: models, tool_call_pairs: tools,
      first_divergence: opts.divergence ?? null,
    },
    has_changes: models.some(p => p.changed || p.added),
  };
}

const at = (second: number) => `2026-01-01T10:00:${String(second).padStart(2, '0')}.000+00:00`;
const records = () => ({
  model_calls: [{ model_call_id: 'MC-1', started_at: at(0) }, { model_call_id: 'MC-2', started_at: at(2) }],
  tool_calls: [{ tool_call_id: 'TC-1', tool_name: 'fetch', started_at: at(1) }],
});
const RAW = answer([same('MC-1'), changed('MC-2')], { divergence: divergedAt('MC-2') });

const open = () => fireEvent.click(screen.getByRole('button', { name: 'Show calls in time order' }));
const region = () => screen.getByRole('region', { name: 'Calls in time order' });
const callIds = () => within(region()).getAllByRole('rowheader', { name: /^(model call|tool call)/ })
  .map(h => /(MC-\d+|TC-\d+)/.exec(h.textContent ?? '')![1]);
const rowOf = (id: string) => within(region()).getByRole('rowheader', { name: new RegExp(`${id}$`) }).closest('tr') as HTMLElement;

describe('the two-run view in time order', () => {
  const view = (raw: unknown = RAW, a = records()) => render(<AlignedDiffView raw={raw} recordsA={a} recordsB={records()} />);

  it('interleaves model and tool calls by when the baseline started them', () => {
    view();
    expect(screen.queryByRole('region', { name: 'Calls in time order' })).toBeNull();

    open();

    expect(callIds()).toEqual(['MC-1', 'TC-1', 'MC-2']);
    expect(rowOf('TC-1')).toHaveTextContent('+1.0 s');
    expect(rowOf('MC-2')).toHaveTextContent('Changed');
    expect(rowOf('MC-2')).toHaveTextContent('First divergence');
    expect(region()).toHaveTextContent('Run B: first divergence at row 3, a model call changed.');
  });

  it('claims no order when a call has no start time', () => {
    const untimed = records();
    delete (untimed.tool_calls[0] as { started_at?: string }).started_at;
    view(RAW, untimed);
    open();

    expect(region()).toHaveTextContent('Some baseline call has no start time, so no order across model and tool calls is recorded.');
    expect(within(region()).queryByRole('table')).toBeNull();
  });

  it('counts a call only the other run has, without placing it', () => {
    const added = answer([same('MC-1'), same('MC-2'), { added: true, model_call_id_b: 'MC-3' }], {
      divergence: {
        index: 3, index_a: null, index_b: 3, stream: 'model_calls', event_type: 'model_call', reason: 'added',
        aspects: [], record_id_a: null, record_id_b: 'MC-3', timeline: 'started_at',
      },
    });
    view(added);
    open();

    expect(callIds()).toEqual(['MC-1', 'TC-1', 'MC-2']);
    expect(region()).toHaveTextContent('Run B: first divergence is a model call only Run B has, so it has no row.');
    expect(within(region()).getByRole('rowheader', { name: 'Only in another run (not placed)' }).closest('tr'))
      .toHaveTextContent('1 call');
  });

  it('is not offered without the records', () => {
    render(<AlignedDiffView raw={RAW} />);
    expect(screen.queryByRole('button', { name: 'Show calls in time order' })).toBeNull();
  });

  it('draws a bounded number of rows and still names a later first divergence', () => {
    const many = Array.from({ length: 350 }, (_, i) => `MC-${i}`);
    const raw = answer(many.map((id, i) => (i === 320 ? changed(id) : same(id))), { tools: [], divergence: divergedAt('MC-320') });
    const a = { model_calls: many.map((id, i) => ({ model_call_id: id, started_at: `2026-01-01T10:00:00.${String(i).padStart(6, '0')}` })), tool_calls: [] };
    render(<AlignedDiffView raw={raw} recordsA={a} recordsB={a} />);
    open();

    expect(callIds()).toHaveLength(300);
    expect(region()).toHaveTextContent('Run B: first divergence at row 321, a model call changed.');
    fireEvent.click(within(region()).getByRole('button', { name: 'Show 50 more rows' }));
    expect(callIds()).toHaveLength(350);
  });
});

describe('several runs in time order', () => {
  const serve = () => diffMock.mockImplementation(async (_base: string, other: string) => {
    if (other === 'ONE') return RAW;
    throw Object.assign(new Error('run not found'), { status: 404 });
  });

  async function shown() {
    render(<DiffTab initialIds={['BASE', 'ONE', 'TWO']} />);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Show calls in time order' })).toBeInTheDocument());
    await waitFor(() => expect(screen.queryAllByText('comparing…')).toHaveLength(0));
  }

  it('loads only the baseline, only when asked, and gives each run a column', async () => {
    serve();
    getRunMock.mockResolvedValue(records());
    await shown();
    expect(getRunMock).not.toHaveBeenCalled();

    open();
    await waitFor(() => expect(callIds()).toEqual(['MC-1', 'TC-1', 'MC-2']));

    expect(getRunMock.mock.calls.map(c => c[0])).toEqual(['BASE']);
    const [, one, two] = within(rowOf('MC-2')).getAllByRole('cell');
    expect(one).toHaveTextContent('Changed');
    expect(two).toHaveTextContent('no comparison');
    expect(region()).toHaveTextContent('Run 3: no comparison.');
  });

  it('says why when the baseline records cannot be loaded', async () => {
    serve();
    getRunMock.mockRejectedValue(Object.assign(new Error('capsule too large'), { status: 413 }));
    await shown();
    open();

    await waitFor(() => expect(region()).toHaveTextContent('The baseline’s records could not be loaded: capsule too large'));
    expect(within(region()).queryByRole('table')).toBeNull();
  });
});
