/**
 * Issue #270 (second slice) — stepping through differences, a truthful N-run
 * verdict, and swapping A/B.
 *
 * - Previous/Next difference (and ↓/↑, j/k, Home/End on a differing row) move focus
 *   between the server's changed, added and removed pairs, and announce each step.
 * - The N-run cards read the server's verdict: "no differences" only for a complete
 *   comparison that found none. They never say "identical", and skipped record
 *   lines make them "incomplete" (the case `nova diff --assert-no-regressions`
 *   exits 2 on).
 * - Swap re-runs the comparison the other way round instead of relabelling A→B
 *   results as B→A.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import AlignedDiffView from '@/components/diff/AlignedDiffView';
import {
  buildAlignedComparison,
  comparisonVerdict,
  differenceKeys,
} from '@/components/diff/alignedComparison';
import DiffTab from '@/components/dashboard/tabs/DiffTab';
import { SINGLE_KEY_SHORTCUTS_KEY } from '@/lib/shortcuts';

const { diffMock } = vi.hoisted(() => ({ diffMock: vi.fn() }));
vi.mock('@/lib/api', () => ({
  api: {
    diff: diffMock,
    listRuns: vi.fn().mockResolvedValue({ runs: [] }),
    getRun: vi.fn().mockRejectedValue(new Error('not mocked')),
  },
}));

const ZERO_SKIPPED = { a: { model_calls: 0, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } };
const ONE_SKIPPED = { a: { model_calls: 0, tool_calls: 1 }, b: { model_calls: 0, tool_calls: 0 } };

/** `/api/diff` shape: two model-call and two tool-call differences, one unchanged pair. */
function apiResponse(overrides: Record<string, unknown> = {}, report: Record<string, unknown> = {}) {
  return {
    run_a_id: 'RUN-A',
    run_b_id: 'RUN-B',
    report: {
      run_a_id: 'RUN-A',
      run_b_id: 'RUN-B',
      env_changes: [],
      model_call_pairs: [
        { changed: false, model_call_id_a: 'MC-1', model_call_id_b: 'MC-1' },
        { changed: true, model_call_id_a: 'MC-2', model_call_id_b: 'MC-2', request_changed: true },
        { added: true, model_call_id_b: 'MC-3' },
      ],
      tool_call_pairs: [
        { changed: true, tool_name: 'search', tool_call_id_a: 'TC-1', tool_call_id_b: 'TC-1', status_changed: true, status_a: 'ok', status_b: 'error' },
        { removed: true, tool_name: 'fetch', tool_call_id_a: 'TC-2' },
      ],
      output_changes: [],
      skipped_malformed_lines: ZERO_SKIPPED,
      first_divergence: {
        index: 1, index_a: 1, index_b: 1, stream: 'model_calls', event_type: 'model_call',
        reason: 'changed', aspects: ['request'], record_id_a: 'MC-2', record_id_b: 'MC-2', timeline: 'started_at',
      },
      ...report,
    },
    summary: { changed: 2, added: 1, removed: 1 },
    has_changes: true,
    skipped_malformed_lines: ZERO_SKIPPED,
    ...overrides,
  };
}

const IDENTICAL = apiResponse(
  { summary: { changed: 0, added: 0, removed: 0 }, has_changes: false },
  {
    model_call_pairs: [{ changed: false, model_call_id_a: 'MC-1', model_call_id_b: 'MC-1' }],
    tool_call_pairs: [],
    first_divergence: null,
  },
);

afterEach(() => {
  cleanup();
  diffMock.mockReset();
  localStorage.clear();
  sessionStorage.clear();
  // The Diff tab keeps run A and run B in the URL (#270); jsdom keeps the URL across tests.
  window.history.replaceState({}, '', '/');
});

describe('comparisonVerdict', () => {
  it('counts every listed difference, environment and outputs included', () => {
    const c = buildAlignedComparison(apiResponse({}, { env_changes: [{ field: 'python' }], output_changes: [{ path: 'out.txt' }] }));
    expect(c.differenceCount).toBe(6);
    expect(comparisonVerdict(c)).toEqual({ kind: 'differs', label: '6 differences' });
  });

  it('says "no differences" for a complete comparison that found none', () => {
    expect(comparisonVerdict(buildAlignedComparison(IDENTICAL))).toEqual({ kind: 'no_differences', label: 'no differences' });
  });

  it('is "incomplete", not "no differences", when record lines were skipped', () => {
    const v = comparisonVerdict(buildAlignedComparison({ ...IDENTICAL, skipped_malformed_lines: ONE_SKIPPED }));
    expect(v).toEqual({ kind: 'incomplete', label: 'incomplete' });
  });

  it('keeps the difference count beside "incomplete"', () => {
    const v = comparisonVerdict(buildAlignedComparison(apiResponse({ skipped_malformed_lines: ONE_SKIPPED })));
    expect(v).toEqual({ kind: 'incomplete', label: '4 differences · incomplete' });
  });

  it('follows the server when it reports changes it does not list', () => {
    const v = comparisonVerdict(buildAlignedComparison({ ...IDENTICAL, has_changes: true }));
    expect(v).toEqual({ kind: 'differs', label: 'differs' });
  });

  it('never uses the word "identical"', () => {
    for (const raw of [IDENTICAL, apiResponse(), { ...IDENTICAL, skipped_malformed_lines: ONE_SKIPPED }, null, 'garbage']) {
      expect(comparisonVerdict(buildAlignedComparison(raw)).label).not.toMatch(/identical/i);
    }
  });
});

describe('differenceKeys', () => {
  it('lists differing pairs in display order: model calls, then tool calls', () => {
    expect(differenceKeys(buildAlignedComparison(apiResponse()))).toEqual(['model_calls-1', 'model_calls-2', 'tool_calls-0', 'tool_calls-1']);
  });

  it('is empty for identical, one-sided-empty and malformed responses', () => {
    expect(differenceKeys(buildAlignedComparison(IDENTICAL))).toEqual([]);
    expect(differenceKeys(buildAlignedComparison(apiResponse({}, { model_call_pairs: [], tool_call_pairs: [] })))).toEqual([]);
    expect(differenceKeys(buildAlignedComparison({ report: { model_call_pairs: 'nope', tool_call_pairs: null } }))).toEqual([]);
  });

  it('includes calls present in only one run', () => {
    const keys = differenceKeys(buildAlignedComparison(apiResponse({}, {
      model_call_pairs: [{ added: true, model_call_id_b: 'MC-9' }],
      tool_call_pairs: [{ removed: true, tool_name: 'x', tool_call_id_a: 'TC-9' }],
    })));
    expect(keys).toEqual(['model_calls-0', 'tool_calls-0']);
  });
});

function row(key: string): HTMLElement {
  const el = document.querySelector<HTMLElement>(`[id$="-row-${key}"]`);
  if (!el) throw new Error(`no row ${key}`);
  return el;
}

describe('<AlignedDiffView> difference navigation', () => {
  it('steps forward and back through the differing pairs and announces each step', () => {
    render(<AlignedDiffView raw={apiResponse()} />);
    const prev = screen.getByRole('button', { name: 'Previous difference' });
    const next = screen.getByRole('button', { name: 'Next difference' });
    expect(prev).toBeDisabled();

    fireEvent.click(next);
    expect(document.activeElement).toBe(row('model_calls-1'));
    expect(screen.getByTestId('difference-announcement')).toHaveTextContent('Difference 1 of 4: Model calls pair #1 — Changed (first divergence).');

    fireEvent.click(next);
    expect(document.activeElement).toBe(row('model_calls-2'));
    fireEvent.click(next);
    fireEvent.click(next);
    expect(document.activeElement).toBe(row('tool_calls-1'));
    expect(screen.getByTestId('difference-announcement')).toHaveTextContent('Difference 4 of 4: Tool calls pair #1 — Removed in B.');
    expect(next).toBeDisabled();

    fireEvent.click(prev);
    expect(document.activeElement).toBe(row('tool_calls-0'));
  });

  it('moves with ↓/↑, j/k, Home and End once focus is on a differing row', () => {
    render(<AlignedDiffView raw={apiResponse()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Next difference' }));
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowDown' });
    expect(document.activeElement).toBe(row('model_calls-2'));
    fireEvent.keyDown(document.activeElement!, { key: 'j' });
    expect(document.activeElement).toBe(row('tool_calls-0'));
    fireEvent.keyDown(document.activeElement!, { key: 'k' });
    expect(document.activeElement).toBe(row('model_calls-2'));
    fireEvent.keyDown(document.activeElement!, { key: 'End' });
    expect(document.activeElement).toBe(row('tool_calls-1'));
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowDown' });
    expect(document.activeElement).toBe(row('tool_calls-1'));
    fireEvent.keyDown(document.activeElement!, { key: 'Home' });
    expect(document.activeElement).toBe(row('model_calls-1'));
  });

  it('ignores j/k when single-key shortcuts are turned off, and with a modifier held', () => {
    localStorage.setItem(SINGLE_KEY_SHORTCUTS_KEY, 'off');
    render(<AlignedDiffView raw={apiResponse()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Next difference' }));
    const start = document.activeElement;
    fireEvent.keyDown(start!, { key: 'j' });
    expect(document.activeElement).toBe(start);
    fireEvent.keyDown(start!, { key: 'ArrowDown', altKey: true });
    expect(document.activeElement).toBe(start);
    fireEvent.keyDown(start!, { key: 'ArrowDown' });
    expect(document.activeElement).toBe(row('model_calls-2'));
  });

  it('continues from the first divergence after "Go to first divergence"', () => {
    render(<AlignedDiffView raw={apiResponse()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Go to first divergence' }));
    expect(document.activeElement).toBe(row('model_calls-1'));
    fireEvent.click(screen.getByRole('button', { name: 'Next difference' }));
    expect(document.activeElement).toBe(row('model_calls-2'));
  });

  it('keeps differing rows out of the Tab order and unchanged rows unfocusable', () => {
    render(<AlignedDiffView raw={apiResponse()} />);
    expect(row('model_calls-1')).toHaveAttribute('tabindex', '-1');
    expect(row('tool_calls-1')).toHaveAttribute('tabindex', '-1');
    expect(row('model_calls-0')).not.toHaveAttribute('tabindex');
  });

  it('still reaches every difference with "Show only differences" on', () => {
    render(<AlignedDiffView raw={apiResponse()} />);
    fireEvent.click(screen.getByRole('checkbox', { name: 'Show only differences' }));
    const next = screen.getByRole('button', { name: 'Next difference' });
    for (let i = 0; i < 4; i += 1) fireEvent.click(next);
    expect(document.activeElement).toBe(row('tool_calls-1'));
  });

  it('disables both buttons when nothing differs, or the response is malformed', () => {
    render(<AlignedDiffView raw={IDENTICAL} />);
    expect(screen.getByRole('button', { name: 'Previous difference' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Next difference' })).toBeDisabled();
    expect(screen.getByText('No changed, added or removed call to step through.')).toBeInTheDocument();
    cleanup();
    render(<AlignedDiffView raw="not a diff" />);
    expect(screen.getByRole('button', { name: 'Next difference' })).toBeDisabled();
  });
});

describe('DiffTab N-run cards', () => {
  it('reads the server verdict per card: differs, no differences, incomplete — never "identical"', async () => {
    diffMock.mockImplementation(async (_base: string, other: string) => {
      if (other === 'CHANGED') return apiResponse();
      if (other === 'SAME') return IDENTICAL;
      if (other === 'PARTIAL') return { ...IDENTICAL, skipped_malformed_lines: ONE_SKIPPED };
      throw new Error('run not found');
    });
    render(<DiffTab initialIds={['BASE', 'CHANGED', 'SAME', 'PARTIAL', 'MISSING']} />);
    await waitFor(() => expect(document.querySelectorAll('[data-verdict="differs"], [data-verdict="no_differences"], [data-verdict="incomplete"]')).toHaveLength(3));

    expect(screen.getByText('4 differences')).toHaveAttribute('data-verdict', 'differs');
    expect(screen.getByText('no differences')).toHaveAttribute('data-verdict', 'no_differences');
    expect(screen.getByText('incomplete')).toHaveAttribute('data-verdict', 'incomplete');
    expect(screen.queryByText(/identical/i)).toBeNull();
    expect(screen.getByText('Error: run not found')).toBeInTheDocument();

    const lines = screen.getAllByTestId('multi-first-divergence').map(el => el.textContent);
    expect(lines).toContain('First divergence: Step 1: model call changed (request)');
    expect(lines).toContain('First divergence: none in model or tool calls');
  });

  it('shows "not derivable" for a server that reports no first divergence', async () => {
    const resp = apiResponse();
    const { first_divergence: _fd, ...report } = resp.report;
    diffMock.mockResolvedValue({ ...resp, report });
    render(<DiffTab initialIds={['BASE', 'X', 'Y']} />);
    await waitFor(() => expect(screen.getAllByTestId('multi-first-divergence')).toHaveLength(2));
    for (const el of screen.getAllByTestId('multi-first-divergence')) {
      expect(el).toHaveTextContent(/First divergence: not derivable\./);
    }
  });
});

describe('DiffTab swap A/B', () => {
  it('swaps the inputs and re-runs the comparison the other way round', async () => {
    diffMock.mockResolvedValue(apiResponse());
    render(<DiffTab initialIds={['RUN-A', 'RUN-B']} />);
    await waitFor(() => expect(diffMock).toHaveBeenCalledWith('RUN-A', 'RUN-B'));
    await screen.findByTestId('aligned-diff');

    fireEvent.click(screen.getByRole('button', { name: 'Swap run A and run B' }));
    await waitFor(() => expect(diffMock).toHaveBeenLastCalledWith('RUN-B', 'RUN-A'));
    expect(screen.getByLabelText('Run A')).toHaveValue('RUN-B');
    expect(screen.getByLabelText('Run B')).toHaveValue('RUN-A');
  });

  it('only swaps the inputs when no comparison is on screen', async () => {
    render(<DiffTab />);
    fireEvent.change(screen.getByLabelText('Run A'), { target: { value: 'ONE' } });
    fireEvent.click(screen.getByRole('button', { name: 'Swap run A and run B' }));
    expect(screen.getByLabelText('Run A')).toHaveValue('');
    expect(screen.getByLabelText('Run B')).toHaveValue('ONE');
    expect(diffMock).not.toHaveBeenCalled();
    expect(within(document.body).queryByTestId('aligned-diff')).toBeNull();
  });
});
