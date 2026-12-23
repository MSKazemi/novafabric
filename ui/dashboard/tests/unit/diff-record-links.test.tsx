/**
 * From a comparison to its evidence: each pair's record ids open that run's event
 * (the `?run=&event=` link the Run Explorer reads), each run opens its own views,
 * the pair detail says which run did not store a call's content, and an N-run card
 * says when a first divergence may not be the first.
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
  getRunMock.mockReset().mockRejectedValue(new Error('not mocked'));
  sessionStorage.clear();
  window.history.replaceState({}, '', '/');
});
afterEach(cleanup);

const WHY = 'digest from another installation';
const model = (n: number, extra: Record<string, unknown> = {}) => ({
  changed: false, request_changed: false, response_changed: false,
  model_call_id_a: `MC-${n}`, model_call_id_b: `MC-${n}`, ...extra,
});
const changed = (n: number) => model(n, { changed: true, response_changed: true });
const divergenceAt = (n: number) => ({
  index: n, index_a: n, index_b: n, stream: 'model_calls', event_type: 'model_call', reason: 'changed',
  aspects: ['response'], record_id_a: `MC-${n}`, record_id_b: `MC-${n}`, timeline: 'per_stream',
});

function response(
  modelPairs: Array<Record<string, unknown>>,
  opts: { tools?: Array<Record<string, unknown>>; divergence?: unknown } = {},
) {
  const tools = opts.tools ?? [];
  return {
    run_a_id: 'RUN-A',
    run_b_id: 'RUN-B',
    report: {
      run_a_id: 'RUN-A', run_b_id: 'RUN-B', env_changes: [], model_call_pairs: modelPairs,
      tool_call_pairs: tools, output_changes: [], first_divergence: opts.divergence ?? null,
    },
    has_changes: [...modelPairs, ...tools].some(p => p.changed || p.added || p.removed),
  };
}

const records = (model_calls: unknown[], tool_calls: unknown[] = []) => ({ model_calls, tool_calls });
const ids = (...n: number[]) => records(n.map(i => ({ model_call_id: `MC-${i}` })));

const table = (name: 'Model calls' | 'Tool calls') => screen.getByRole('table', { name: new RegExp(`^${name}`) });
const rowOf = (pair: number, name: 'Model calls' | 'Tool calls' = 'Model calls') =>
  within(table(name)).getByText(`#${pair}`).closest('tr') as HTMLElement;
const query = (link: HTMLElement) => Object.fromEntries(new URL(link.getAttribute('href') as string, 'http://x').searchParams);
const links = (el: HTMLElement) => within(el).queryAllByRole('link') as HTMLAnchorElement[];

describe('record links in the aligned comparison', () => {
  const raw = response([changed(0), model(1)], {
    tools: [{ removed: true, tool_name: 'fetch', tool_call_id_a: 'TC-1' }],
    divergence: divergenceAt(0),
  });

  it('opens each record as that run\'s event', () => {
    render(<AlignedDiffView raw={raw} />);
    const [a, b] = links(rowOf(0));
    expect(query(a)).toEqual({ tab: 'runs', run: 'RUN-A', view: 'events', event: 'model:MC-0' });
    expect(query(b)).toEqual({ tab: 'runs', run: 'RUN-B', view: 'events', event: 'model:MC-0' });
    expect(a).toHaveAccessibleName('MC-0: open in the events of run A');
    // Unchanged pairs link too; a removed call has no record in run B.
    expect(links(rowOf(1))).toHaveLength(2);
    const tool = links(rowOf(0, 'Tool calls'));
    expect(tool).toHaveLength(1);
    expect(query(tool[0])).toMatchObject({ run: 'RUN-A', event: 'tool:TC-1' });
  });

  it('opens in the app without toggling the row', () => {
    const open = vi.fn();
    render(<AlignedDiffView raw={raw} recordsA={ids(0, 1)} recordsB={ids(0, 1)} onOpenInvestigation={open} />);
    expect(rowOf(0)).toHaveAttribute('data-expanded', 'true');
    fireEvent.click(links(rowOf(0))[1]);
    expect(open).toHaveBeenCalledWith('events', { runId: 'RUN-B', eventKey: 'model:MC-0' });
    expect(rowOf(0)).toHaveAttribute('data-expanded', 'true');
  });

  it('keeps only the selected row\'s links in the Tab order', () => {
    render(<AlignedDiffView raw={response([changed(0), changed(1)], { divergence: divergenceAt(0) })} />);
    expect(links(rowOf(0)).map(l => l.tabIndex)).toEqual([0, 0]);
    expect(links(rowOf(1)).map(l => l.tabIndex)).toEqual([-1, -1]);
    fireEvent.click(screen.getByRole('button', { name: 'Next difference' }));
    fireEvent.click(screen.getByRole('button', { name: 'Next difference' }));
    expect(links(rowOf(1)).map(l => l.tabIndex)).toEqual([0, 0]);
    expect(links(rowOf(0)).map(l => l.tabIndex)).toEqual([-1, -1]);
  });

  it('offers no link it cannot stand behind: a shared id, or a record the run does not hold', () => {
    const shared = response([changed(0), model(0)]);
    render(<AlignedDiffView raw={shared} />);
    expect(links(rowOf(0))).toHaveLength(0);
    cleanup();
    render(<AlignedDiffView raw={raw} recordsA={ids(0, 1)} recordsB={ids(1)} />);
    expect(links(rowOf(0)).map(l => query(l).run)).toEqual(['RUN-A']);
    expect(rowOf(0)).toHaveTextContent('MC-0');
  });

  it('links the first divergence and each run', () => {
    render(<AlignedDiffView raw={raw} />);
    const first = screen.getByRole('group', { name: 'First divergence' });
    expect(links(first).map(l => [query(l).run, query(l).event])).toEqual([['RUN-A', 'model:MC-0'], ['RUN-B', 'model:MC-0']]);
    for (const side of ['A', 'B']) {
      const nav = screen.getByRole('navigation', { name: `Investigation context, Run ${side}` });
      expect(within(nav).getByRole('link', { name: 'Run' })).toHaveAttribute('href', expect.stringContaining(`run=RUN-${side}`));
      expect(within(nav).getByRole('link', { name: 'Evidence (verification)' })).toHaveAttribute('href', expect.stringContaining('view=integrity'));
    }
  });
});

describe('content a run did not store', () => {
  const uncompared = response([model(0, { content_changed: false, content_not_comparable: WHY })]);
  const withheld = {
    model_call_id: 'MC-0',
    'otlp.content_withheld': { 'gen_ai.input.messages': { count: 1 }, 'gen_ai.output.messages': { count: 1 } },
  };
  const projected = {
    model_call_id: 'MC-0', 'gen_ai.request.messages': [], 'gen_ai.response.choices': [],
    extensions: { 'io.novafabric.content': { content_stored: false } },
  };
  const stored = { model_call_id: 'MC-0', 'gen_ai.request.messages': [{ role: 'user', content: 'hi' }] };

  const detail = (a: unknown, b: unknown) => {
    render(<AlignedDiffView raw={uncompared} recordsA={records([a])} recordsB={records([b])} />);
    fireEvent.click(screen.getByRole('button', { name: 'Next pair not compared' }));
    return screen.getByTestId('pair-detail');
  };

  it('names the run, and the fields an OTLP record withheld', () => {
    const el = detail(withheld, stored);
    expect(el).toHaveTextContent('Run A did not store the content of gen_ai.input.messages, gen_ai.output.messages.');
    expect(el).not.toHaveTextContent('Run B did not store');
  });

  it('names the run whose capture kept no message content', () => {
    const el = detail(stored, projected);
    expect(el).toHaveTextContent('Run B did not store its message content.');
    expect(el).not.toHaveTextContent('Run A did not store');
  });

  it('believes the record over its label when the content is there', () => {
    const el = detail({ ...projected, 'gen_ai.request.messages': stored['gen_ai.request.messages'] }, stored);
    expect(el).not.toHaveTextContent('did not store');
  });

  it('says a tool record holds only a digest of the arguments', () => {
    const tool = { changed: true, result_changed: true, arguments_changed: false, tool_name: 'search', tool_call_id_a: 'TC-1', tool_call_id_b: 'TC-1' };
    const digestOnly = { tool_call_id: 'TC-1', arguments: {}, extensions: { 'io.novafabric.arguments_digest': 'sha256:abc' } };
    const full = { tool_call_id: 'TC-1', arguments: { q: 'x' } };
    render(<AlignedDiffView
      raw={response([], { tools: [tool], divergence: { ...divergenceAt(0), stream: 'tool_calls', event_type: 'tool_call', record_id_a: 'TC-1', record_id_b: 'TC-1', aspects: ['result'] } })}
      recordsA={records([], [digestOnly])} recordsB={records([], [full])}
    />);
    const el = screen.getByTestId('pair-detail');
    expect(el).toHaveTextContent('Run A did not store the arguments, only their digest.');
    // "read them in full" would promise content that is not there.
    expect(el).not.toHaveTextContent('read them in full');
    expect(el).toHaveTextContent('open the records below to see what each run stored');
  });
});

describe('the Diff tab', () => {
  const caveat = 'an earlier call may differ in content it could not compare';

  it('says on an N-run card that an earlier call may differ', async () => {
    const earlier = response([model(0, { content_not_comparable: WHY }), changed(1)], { divergence: divergenceAt(1) });
    const later = response([changed(0), model(1, { content_not_comparable: WHY })], { divergence: divergenceAt(0) });
    diffMock.mockImplementation(async (_a: string, b: string) => (b === 'ONE' ? earlier : later));
    render(<DiffTab initialIds={['BASE', 'ONE', 'TWO']} />);
    await waitFor(() => expect(screen.getAllByTestId('multi-first-divergence')).toHaveLength(2));
    const [one, two] = screen.getAllByTestId('multi-first-divergence');
    expect(one).toHaveTextContent(caveat);
    expect(two).not.toHaveTextContent(caveat);
  });

  it('asks again for the pair the URL names when the view is opened without ids', async () => {
    // What Back from a run's events gives: the Diff tab is mounted again.
    diffMock.mockResolvedValue(response([model(0)]));
    window.history.replaceState({}, '', '/dashboard?tab=diff&run_a=RUN-A&run_b=RUN-B');
    render(<DiffTab />);
    await waitFor(() => expect(diffMock).toHaveBeenCalledWith('RUN-A', 'RUN-B'));
    expect(await screen.findByTestId('aligned-diff')).toBeInTheDocument();
  });
});
