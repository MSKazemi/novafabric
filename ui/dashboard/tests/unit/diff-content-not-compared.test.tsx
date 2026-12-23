/**
 * Call content the server could not compare, or compared by keyed digest only.
 *
 * A capsule that kept keyed digests in place of content gives pairs the fields
 * `content_changed` and `content_not_comparable` (`DiffEngine`). A pair whose
 * content could not be compared is not known to be equal, so no view may call it
 * unchanged, fold it away with the unchanged pairs or report no differences.
 */
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { adaptDiffReport } from '@/components/dashboard/tabs/DiffTab';
import AlignedDiffView from '@/components/diff/AlignedDiffView';
import { buildAlignedComparison, comparisonVerdict, describeRow } from '@/components/diff/alignedComparison';
import { DiffSection } from '@/components/replay/ReplayViewer';

afterEach(cleanup);

const WHY = 'digest from another installation';

const model = (n: number, extra: Record<string, unknown> = {}) => ({
  changed: false, request_changed: false, response_changed: false, provider_changed: false,
  params_changed: false, changed_params: [], status_changed: false,
  model_call_id_a: `MC-${n}`, model_call_id_b: `MC-${n}`, ...extra,
});
const notCompared = (n: number) => model(n, { content_changed: false, content_not_comparable: WHY });

/** `/api/diff` as the server sends it; `complete` follows `DiffReport.is_complete`. */
function response(
  modelPairs: Array<Record<string, unknown>>,
  opts: { tools?: Array<Record<string, unknown>>; env?: unknown[]; divergence?: unknown } = {},
) {
  const tools = opts.tools ?? [];
  const env = opts.env ?? [];
  const all = [...modelPairs, ...tools];
  const hasChanges = env.length > 0 || all.some(p => p.changed || p.added || p.removed);
  const uncompared = all.filter(p => p.content_not_comparable).length;
  return {
    run_a_id: 'RUN-A',
    run_b_id: 'RUN-B',
    report: {
      run_a_id: 'RUN-A', run_b_id: 'RUN-B', env_changes: env, model_call_pairs: modelPairs,
      tool_call_pairs: tools, output_changes: [], first_divergence: opts.divergence ?? null,
    },
    has_changes: hasChanges,
    complete: hasChanges || uncompared === 0,
    content_not_comparable: uncompared,
  };
}

const ENV = [{ field: 'python.version', before: '3.12.1', after: '3.12.3', severity: 'minor' }];

const rowOf = (stream: 'Model calls' | 'Tool calls', pair: number) => {
  const table = screen.getByRole('table', { name: new RegExp(`^${stream}`) });
  return within(table).getByText(`#${pair}`).closest('tr') as HTMLElement;
};

describe('a pair whose content was not compared', () => {
  it('is named as not compared with the server reason, never as unchanged', () => {
    const c = buildAlignedComparison(response([model(0), notCompared(1)]));
    expect(c.rows.model_calls.map(r => r.verdict)).toEqual(['unchanged', 'not_compared']);
    expect(describeRow(c.rows.model_calls[1])).toBe(`content not compared: ${WHY}`);
    // Not a difference either: nothing was found to differ.
    expect(c.differenceCount).toBe(0);
    expect(comparisonVerdict(c)).toEqual({ kind: 'incomplete', label: 'incomplete · content not compared' });

    render(<AlignedDiffView raw={response([model(0), notCompared(1)])} />);
    expect(rowOf('Model calls', 1)).toHaveTextContent('Content not compared');
    expect(rowOf('Model calls', 1)).not.toHaveTextContent('Unchanged');
    expect(screen.getByRole('table', { name: /^Model calls/ })).toHaveTextContent('1 unchanged, 1 content not compared');
    expect(screen.queryByText(/No differences:/)).not.toBeInTheDocument();
  });

  it('is not folded away with a long run of unchanged pairs, nor hidden by "Show only differences"', () => {
    const pairs = Array.from({ length: 120 }, (_, i) => (i === 60 ? notCompared(i) : model(i)));
    render(<AlignedDiffView raw={response(pairs)} />);
    expect(rowOf('Model calls', 60)).toHaveTextContent('Content not compared');
    fireEvent.click(screen.getByLabelText('Show only differences'));
    expect(rowOf('Model calls', 60)).toHaveTextContent('Content not compared');
  });

  it('is said even when the runs differ elsewhere', () => {
    render(<AlignedDiffView raw={response([notCompared(0), notCompared(1)], { env: ENV })} />);
    expect(screen.getByTestId('content-not-compared')).toHaveTextContent(
      `The content of 2 call pairs could not be compared (${WHY}), so those calls are not known to be the same.`,
    );
    // "none" would say every call agreed.
    const panel = screen.getByRole('group', { name: 'First divergence' });
    expect(panel).toHaveTextContent('Not derivable.');
    expect(panel).not.toHaveTextContent('None in model or tool calls');
  });

  it('qualifies a first divergence found after it', () => {
    const divergence = {
      index: 1, index_a: 1, index_b: 1, stream: 'model_calls', event_type: 'model_call', reason: 'changed',
      aspects: ['params'], record_id_a: 'MC-1', record_id_b: 'MC-1', timeline: 'per_stream',
    };
    render(<AlignedDiffView raw={response([notCompared(0), model(1, { changed: true, params_changed: true })], { divergence })} />);
    expect(screen.getByRole('group', { name: 'First divergence' })).toHaveTextContent(
      'This is the first difference the server could establish: an earlier call may differ in content it could not compare.',
    );
  });

  it('keeps both facts on a pair that also changed', () => {
    const pair = model(0, {
      changed: true, status_changed: true, status_a: 'ok', status_b: 'error',
      content_changed: false, content_not_comparable: WHY,
    });
    const [row] = buildAlignedComparison(response([pair])).rows.model_calls;
    expect(row.verdict).toBe('changed');
    expect(describeRow(row)).toBe(`status ok → error, content not compared: ${WHY}`);
    expect(comparisonVerdict(buildAlignedComparison(response([pair]))).label).toBe('1 difference · content not compared');
  });

  it('is reached from the keyboard with its reason, without moving to a difference', () => {
    const records = (ids: number[]) => ({ model_calls: ids.map(n => ({ model_call_id: `MC-${n}` })), tool_calls: [] });
    const raw = response([model(0, { changed: true, params_changed: true }), notCompared(1), notCompared(2)]);
    render(<AlignedDiffView raw={raw} recordsA={records([0, 1, 2])} recordsB={records([0, 1, 2])} />);

    const next = screen.getByRole('button', { name: 'Next pair not compared' });
    fireEvent.click(next);
    expect(rowOf('Model calls', 1)).toHaveFocus();
    expect(screen.getByTestId('pair-detail')).toHaveTextContent(`could not compare this pair's content (${WHY})`);
    expect(screen.getByTestId('difference-announcement')).toHaveTextContent('Not compared 1 of 2: Model calls pair #1');

    fireEvent.keyDown(rowOf('Model calls', 1), { key: 'ArrowDown' });
    expect(rowOf('Model calls', 2)).toHaveFocus();

    // A click opens that pair; it does not jump to the first difference.
    fireEvent.click(rowOf('Model calls', 1));
    expect(rowOf('Model calls', 1)).toHaveAttribute('aria-expanded', 'true');
    expect(rowOf('Model calls', 0)).toHaveAttribute('aria-expanded', 'false');
  });

  it('offers no such button when every pair was compared', () => {
    render(<AlignedDiffView raw={response([model(0)])} />);
    expect(screen.queryByRole('button', { name: 'Next pair not compared' })).not.toBeInTheDocument();
    expect(screen.queryByTestId('content-not-compared')).not.toBeInTheDocument();
  });

  it('is not "no changes" or "unchanged" in the structural diff', () => {
    const tool = {
      changed: false, arguments_changed: false, result_changed: false, status_changed: false,
      tool_name: 'charge_card', tool_call_id_a: 't1', tool_call_id_b: 't1',
      content_changed: false, content_not_comparable: WHY,
    };
    render(<DiffSection report={adaptDiffReport(response([notCompared(0)], { tools: [tool] }))} />);
    const models = screen.getByText('Model calls').closest('details') as HTMLElement;
    expect(within(models).getByRole('listitem')).toHaveTextContent(`content not compared: ${WHY}`);
    expect(models).not.toHaveTextContent('no changes');
    const tools = screen.getByText('Tool calls').closest('details') as HTMLElement;
    expect(within(tools).getByRole('listitem')).toHaveTextContent('? content not compared');
    expect(tools).not.toHaveTextContent('= unchanged');
    // Above the sections too: the header counts read 0 changed, 0 added, 0 removed.
    expect(screen.getByText(/The content of 2 call pairs could not be compared/)).toBeInTheDocument();
  });
});

describe('a pair whose content differs by keyed digest', () => {
  const pair = model(0, { changed: true, content_changed: true });

  it('says content differs, not "no detail reported"', () => {
    const [row] = buildAlignedComparison(response([pair])).rows.model_calls;
    expect(describeRow(row)).toBe('content');
    const d = adaptDiffReport(response([pair]));
    expect(d.sections.model_calls.pairs[0].changes.map(c => c.field)).toEqual(['content']);
  });

  it('does not send the reader to content the records may not hold', () => {
    const records = { model_calls: [{ model_call_id: 'MC-0' }], tool_calls: [] };
    const divergence = {
      index: 0, index_a: 0, index_b: 0, stream: 'model_calls', event_type: 'model_call', reason: 'changed',
      aspects: ['content'], record_id_a: 'MC-0', record_id_b: 'MC-0', timeline: 'per_stream',
    };
    render(<AlignedDiffView raw={response([pair], { divergence })} recordsA={records} recordsB={records} />);
    expect(screen.getByTestId('pair-detail')).toHaveTextContent(
      'The server found a content difference by comparing keyed digests; these records may not hold the content itself.',
    );
  });
});
