/**
 * Issue #270 (third slice) — a selected pair's fields side by side, readable
 * record JSON, and the first divergence announced on load.
 *
 * - The first divergent pair opens its field detail beneath its row; Previous/Next,
 *   ↓/↑, Enter and a click move or toggle it. "Hide fields" returns focus to the row.
 * - The field table is content-free: metadata, parameters, status, tokens, digests
 *   and only the NUMBER of messages/choices. Record content is not in the DOM until
 *   the user opens a record.
 * - The readable JSON shortens long values and says so; Copy gives the record as
 *   stored, unshortened.
 * - A record that cannot be matched by id (missing capsule, missing id, duplicate
 *   id) is reported, never picked by position.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import AlignedDiffView from '@/components/diff/AlignedDiffView';
import { announceDivergence, buildAlignedComparison } from '@/components/diff/alignedComparison';
import {
  findRecord,
  formatFieldValue,
  pairFieldRows,
  readableJson,
  truncateText,
} from '@/components/diff/pairFields';

const ZERO = { a: { model_calls: 0, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } };
const SECRET = 'prompt-text-that-must-stay-hidden';

function apiResponse(report: Record<string, unknown> = {}) {
  return {
    run_a_id: 'RUN-A',
    run_b_id: 'RUN-B',
    report: {
      run_a_id: 'RUN-A',
      run_b_id: 'RUN-B',
      env_changes: [],
      model_call_pairs: [
        { changed: false, model_call_id_a: 'MC-1', model_call_id_b: 'MC-1' },
        { changed: true, model_call_id_a: 'MC-2', model_call_id_b: 'MC-2', request_changed: true, params_changed: true, changed_params: ['gen_ai.request.temperature'] },
        { added: true, model_call_id_b: 'MC-3' },
      ],
      tool_call_pairs: [
        { changed: true, tool_name: 'search', tool_call_id_a: 'TC-1', tool_call_id_b: 'TC-1', status_changed: true, status_a: 'success', status_b: 'error' },
      ],
      output_changes: [],
      skipped_malformed_lines: ZERO,
      first_divergence: {
        index: 1, index_a: 1, index_b: 1, stream: 'model_calls', event_type: 'model_call',
        reason: 'changed', aspects: ['request', 'params'], record_id_a: 'MC-2', record_id_b: 'MC-2', timeline: 'started_at',
      },
      ...report,
    },
    summary: { changed: 2, added: 1, removed: 0 },
    has_changes: true,
    skipped_malformed_lines: ZERO,
  };
}

function modelCall(id: string, extra: Record<string, unknown> = {}) {
  return {
    model_call_id: id,
    'gen_ai.system': 'openai',
    'gen_ai.request.model': 'gpt-x',
    'gen_ai.request.messages': [{ role: 'user', content: SECRET }],
    'gen_ai.response.choices': [{ message: { content: `${SECRET}-response` } }],
    'gen_ai.request.temperature': 0.2,
    'gen_ai.usage.input_tokens': 10,
    status: 'success',
    ...extra,
  };
}

const RECORDS_A = {
  model_calls: [modelCall('MC-1'), modelCall('MC-2')],
  tool_calls: [{ tool_call_id: 'TC-1', tool_name: 'search', status: 'success', arguments: { q: SECRET }, extensions: { 'io.novafabric.result_digest': 'sha256:aaa' } }],
};
const RECORDS_B = {
  model_calls: [
    modelCall('MC-1'),
    modelCall('MC-2', { 'gen_ai.request.temperature': 0.9, 'gen_ai.request.seed': 7, note: 'x'.repeat(500) }),
    modelCall('MC-3'),
  ],
  tool_calls: [{ tool_call_id: 'TC-1', tool_name: 'search', status: 'error', error: { type: 'Timeout' }, arguments: { q: SECRET }, extensions: { 'io.novafabric.result_digest': 'sha256:bbb' } }],
};

function row(key: string): HTMLElement {
  const el = document.querySelector<HTMLElement>(`[id$="-row-${key}"]`);
  if (!el) throw new Error(`no row ${key}`);
  return el;
}

afterEach(() => {
  cleanup();
});

describe('findRecord', () => {
  it('finds the one record with the pair id', () => {
    expect(findRecord(RECORDS_B.model_calls, 'model_calls', 'MC-2', true)).toEqual({ kind: 'found', record: RECORDS_B.model_calls[1] });
  });

  it('reports the empty side of an added or removed pair as "no call"', () => {
    expect(findRecord(RECORDS_A.model_calls, 'model_calls', null, false)).toEqual({ kind: 'no_call' });
  });

  it('never picks a record by position when it cannot match by id', () => {
    expect(findRecord(null, 'model_calls', 'MC-2', true)).toMatchObject({ kind: 'unavailable', why: expect.stringMatching(/could not be loaded/) });
    expect(findRecord(RECORDS_A.model_calls, 'model_calls', null, true)).toMatchObject({ kind: 'unavailable', why: expect.stringMatching(/no record id/) });
    expect(findRecord(RECORDS_A.model_calls, 'model_calls', 'MC-9', true)).toMatchObject({ kind: 'unavailable', why: 'Record MC-9 is not in the loaded capsule.' });
    const dup = [modelCall('MC-2'), modelCall('MC-2')];
    expect(findRecord(dup, 'model_calls', 'MC-2', true)).toMatchObject({ kind: 'unavailable', why: expect.stringMatching(/2 records share the id MC-2/) });
  });

  it('matches tool calls by tool_call_id, not model_call_id', () => {
    expect(findRecord([{ model_call_id: 'TC-1' }], 'tool_calls', 'TC-1', true).kind).toBe('unavailable');
    expect(findRecord(RECORDS_A.tool_calls, 'tool_calls', 'TC-1', true).kind).toBe('found');
  });
});

describe('pairFieldRows', () => {
  it('lays model-call metadata side by side and marks each differing field', () => {
    const rows = pairFieldRows('model_calls', RECORDS_A.model_calls[1], RECORDS_B.model_calls[1]);
    const byKey = Object.fromEntries(rows.map(r => [r.key, r]));
    expect(byKey['gen_ai.system']).toMatchObject({ a: 'openai', b: 'openai', differs: false });
    expect(byKey['gen_ai.request.temperature']).toMatchObject({ label: 'Param temperature', a: '0.2', b: '0.9', differs: true });
    // A parameter recorded on one side only is a difference, as in the engine.
    expect(byKey['gen_ai.request.seed']).toMatchObject({ a: null, b: '7', differs: true });
    expect(byKey['messages.count']).toMatchObject({ label: 'Request messages (count)', a: '1', b: '1', differs: false });
    expect(byKey['choices.count']).toMatchObject({ a: '1', b: '1' });
  });

  it('never puts message, choice or argument content in a field', () => {
    const text = JSON.stringify([
      pairFieldRows('model_calls', RECORDS_A.model_calls[1], RECORDS_B.model_calls[1]),
      pairFieldRows('tool_calls', RECORDS_A.tool_calls[0], RECORDS_B.tool_calls[0]),
    ]);
    expect(text).not.toContain(SECRET);
    expect(text).not.toContain('gen_ai.request.messages');
  });

  it('shows tool status, error type and digests', () => {
    const rows = pairFieldRows('tool_calls', RECORDS_A.tool_calls[0], RECORDS_B.tool_calls[0]);
    const byKey = Object.fromEntries(rows.map(r => [r.key, r]));
    expect(byKey.status).toMatchObject({ a: 'success', b: 'error', differs: true });
    expect(byKey['error.type']).toMatchObject({ a: null, b: 'Timeout', differs: true });
    expect(byKey['io.novafabric.result_digest']).toMatchObject({ a: 'sha256:aaa', b: 'sha256:bbb', differs: true });
    expect(byKey.tool_name.differs).toBe(false);
  });

  it('lists one side only for an added call, and leaves out fields neither side has', () => {
    const rows = pairFieldRows('model_calls', null, RECORDS_B.model_calls[2]);
    expect(rows.every(r => r.a === null && r.differs)).toBe(true);
    expect(rows.find(r => r.key === 'gen_ai.response.model')).toBeUndefined();
  });

  it('compares full values, so values that only differ past the cut still differ', () => {
    const long = 'p'.repeat(300);
    const rows = pairFieldRows('model_calls', { 'gen_ai.response.id': `${long}a` }, { 'gen_ai.response.id': `${long}b` });
    expect(rows[0].a).toBe(rows[0].b);
    expect(rows[0].differs).toBe(true);
  });

  it('ignores key order inside object values', () => {
    const rows = pairFieldRows('tool_calls', { error: { type: 'E' }, extensions: { 'io.novafabric.arguments_digest': { x: 1, y: 2 } } },
      { error: { type: 'E' }, extensions: { 'io.novafabric.arguments_digest': { y: 2, x: 1 } } });
    expect(rows.every(r => !r.differs)).toBe(true);
  });
});

describe('truncation', () => {
  it('cuts long text and says how much was left out', () => {
    expect(truncateText('abcdef', 6)).toBe('abcdef');
    expect(truncateText('abcdefgh', 6)).toBe('abcdef… (2 more characters)');
    expect(truncateText('abcdefg', 6)).toBe('abcdef… (1 more character)');
    expect(formatFieldValue({ a: 1 })).toBe('{"a":1}');
  });

  it('shortens long JSON string values and caps the whole text', () => {
    const r = readableJson({ short: 'ok', long: 'z'.repeat(50) }, { maxString: 10, maxChars: 10_000 });
    expect(r.shortenedStrings).toBe(1);
    expect(r.cut).toBe(false);
    expect(r.text).toContain('"ok"');
    expect(r.text).toContain(`${'z'.repeat(10)}… (40 more characters)`);
    const big = readableJson({ items: Array.from({ length: 100 }, (_, i) => i) }, { maxChars: 50 });
    expect(big.cut).toBe(true);
    expect(big.text).toHaveLength(50);
    expect(big.fullLength).toBeGreaterThan(50);
  });
});

describe('announceDivergence', () => {
  it('words the first divergence as one sentence, apart from the visible summary', () => {
    const c = buildAlignedComparison(apiResponse());
    if (c.firstDivergence.kind !== 'found') throw new Error('expected a divergence');
    expect(announceDivergence(c.firstDivergence.detail)).toBe('First divergence is at step 1, a model call changed (request, params).');
  });
});

describe('<AlignedDiffView> pair detail', () => {
  it('announces the first divergence when a comparison loads', () => {
    render(<AlignedDiffView raw={apiResponse()} recordsA={RECORDS_A} recordsB={RECORDS_B} />);
    expect(screen.getByTestId('difference-announcement')).toHaveTextContent('First divergence is at step 1, a model call changed (request, params).');
  });

  it('opens the first divergent pair beneath its row, with the differing fields named', () => {
    render(<AlignedDiffView raw={apiResponse()} recordsA={RECORDS_A} recordsB={RECORDS_B} />);
    expect(row('model_calls-1')).toHaveAttribute('aria-expanded', 'true');
    expect(row('model_calls-2')).toHaveAttribute('aria-expanded', 'false');
    expect(row('model_calls-0')).not.toHaveAttribute('aria-expanded');
    const detail = screen.getByRole('region', { name: 'Fields of Model calls pair #1' });
    const table = within(detail).getByRole('table', { name: /Recorded fields, run A beside run B: \d+ of \d+ differ/ });
    const temp = within(table).getByRole('rowheader', { name: 'Param temperature' }).closest('tr')!;
    expect(temp).toHaveAttribute('data-differs', 'true');
    expect(within(temp).getByText('differs')).toBeInTheDocument();
    expect(within(temp).getByText('0.2')).toBeInTheDocument();
    expect(within(temp).getByText('0.9')).toBeInTheDocument();
    expect(within(detail).getByText(/The server reports a request change/)).toBeInTheDocument();
  });

  it('keeps record content out of the page until a record is opened', () => {
    const { container } = render(<AlignedDiffView raw={apiResponse()} recordsA={RECORDS_A} recordsB={RECORDS_B} />);
    expect(container.textContent).not.toContain(SECRET);
    const show = screen.getByRole('button', { name: 'Show run B record as stored' });
    expect(show).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(show);
    expect(screen.getByRole('button', { name: 'Hide run B record' })).toHaveAttribute('aria-expanded', 'true');
    const json = screen.getByRole('region', { name: 'Run B record as stored, Model calls pair #1' });
    expect(json).toHaveAttribute('tabindex', '0');
    expect(json.textContent).toContain(SECRET);
    // The 500-character value is shortened, and the page says so.
    expect(json.textContent).toContain('(300 more characters)');
    expect(screen.getByText(/1 long value shortened for reading/)).toBeInTheDocument();
  });

  it('copies the record as stored, unshortened, and announces it', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    const descriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    try {
      render(<AlignedDiffView raw={apiResponse()} recordsA={RECORDS_A} recordsB={RECORDS_B} />);
      fireEvent.click(screen.getByRole('button', { name: 'Copy run B record JSON' }));
      await waitFor(() => expect(screen.getByText('Run B record copied.')).toBeInTheDocument());
      expect(writeText).toHaveBeenCalledWith(JSON.stringify(RECORDS_B.model_calls[1], null, 2));
      expect(writeText.mock.calls[0][0]).toContain('x'.repeat(500));
    } finally {
      if (descriptor) Object.defineProperty(navigator, 'clipboard', descriptor);
      else Reflect.deleteProperty(navigator, 'clipboard');
    }
  });

  it('says how to copy by hand when the clipboard is unavailable', async () => {
    const descriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: vi.fn().mockRejectedValue(new Error('denied')) } });
    try {
      render(<AlignedDiffView raw={apiResponse()} recordsA={RECORDS_A} recordsB={RECORDS_B} />);
      fireEvent.click(screen.getByRole('button', { name: 'Copy run A record JSON' }));
      await waitFor(() => expect(screen.getByText(/Clipboard unavailable/)).toBeInTheDocument());
    } finally {
      if (descriptor) Object.defineProperty(navigator, 'clipboard', descriptor);
      else Reflect.deleteProperty(navigator, 'clipboard');
    }
  });

  it('moves the detail with Next difference, and toggles it with Enter and a click', () => {
    render(<AlignedDiffView raw={apiResponse()} recordsA={RECORDS_A} recordsB={RECORDS_B} />);
    fireEvent.click(screen.getByRole('button', { name: 'Next difference' }));
    fireEvent.click(screen.getByRole('button', { name: 'Next difference' }));
    expect(document.activeElement).toBe(row('model_calls-2'));
    expect(row('model_calls-1')).toHaveAttribute('aria-expanded', 'false');
    const detail = screen.getByRole('region', { name: 'Fields of Model calls pair #2' });
    expect(within(detail).getByText('Run A: no call (added in B).')).toBeInTheDocument();

    fireEvent.keyDown(row('model_calls-2'), { key: 'Enter' });
    expect(screen.queryByTestId('pair-detail')).toBeNull();
    fireEvent.keyDown(row('model_calls-2'), { key: 'Enter' });
    expect(screen.getByTestId('pair-detail')).toBeInTheDocument();

    fireEvent.click(row('tool_calls-0'));
    expect(document.activeElement).toBe(row('tool_calls-0'));
    const tool = screen.getByRole('region', { name: 'Fields of Tool calls pair #0' });
    expect(within(tool).getByRole('rowheader', { name: 'Error type' }).closest('tr')).toHaveAttribute('data-differs', 'true');
    fireEvent.click(row('tool_calls-0'));
    expect(screen.queryByTestId('pair-detail')).toBeNull();
  });

  it('does not toggle the detail when a click ends a text selection in the row', () => {
    render(<AlignedDiffView raw={apiResponse()} recordsA={RECORDS_A} recordsB={RECORDS_B} />);
    const getSelection = vi.spyOn(window, 'getSelection').mockReturnValue({ toString: () => 'MC-2' } as Selection);
    try {
      fireEvent.click(row('model_calls-1'));
      expect(screen.getByTestId('pair-detail')).toBeInTheDocument();
      fireEvent.click(row('tool_calls-0'));
      expect(screen.queryByRole('region', { name: 'Fields of Tool calls pair #0' })).toBeNull();
      // Enter still toggles.
      fireEvent.keyDown(row('model_calls-1'), { key: 'Enter' });
      expect(screen.queryByTestId('pair-detail')).toBeNull();
    } finally {
      getSelection.mockRestore();
    }
    fireEvent.click(row('model_calls-1'));
    expect(screen.getByTestId('pair-detail')).toBeInTheDocument();
  });

  it('"Hide fields" closes the detail and returns focus to its row', () => {
    render(<AlignedDiffView raw={apiResponse()} recordsA={RECORDS_A} recordsB={RECORDS_B} />);
    fireEvent.click(screen.getByRole('button', { name: 'Hide fields' }));
    expect(screen.queryByTestId('pair-detail')).toBeNull();
    expect(document.activeElement).toBe(row('model_calls-1'));
    expect(row('model_calls-1')).toHaveAttribute('aria-expanded', 'false');
  });

  it('says a run could not be loaded instead of showing a guessed record', () => {
    render(<AlignedDiffView raw={apiResponse()} recordsA={null} recordsB={RECORDS_B} />);
    const detail = screen.getByTestId('pair-detail');
    expect(within(detail).getByText('Run A: The run could not be loaded, so its record is not shown.')).toBeInTheDocument();
    expect(within(detail).queryByRole('button', { name: /run A record/ })).toBeNull();
    expect(within(detail).getByRole('button', { name: 'Show run B record as stored' })).toBeInTheDocument();
  });

  it('opens no detail without records, as before', () => {
    render(<AlignedDiffView raw={apiResponse()} />);
    expect(screen.queryByTestId('pair-detail')).toBeNull();
    expect(row('model_calls-1')).not.toHaveAttribute('aria-expanded');
  });
});
