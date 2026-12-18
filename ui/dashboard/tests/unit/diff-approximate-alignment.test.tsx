/**
 * The engine marks a comparison whose alignment it bounded
 * (`approximate_alignment`). Every dashboard surface that shows pairs or counts
 * says so, and says nothing when the alignment is exact.
 */
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { adaptDiffReport } from '@/components/dashboard/tabs/DiffTab';
import AlignedDiffView from '@/components/diff/AlignedDiffView';
import { buildAlignedComparison, comparisonVerdict, slimDiffResponse } from '@/components/diff/alignedComparison';
import { DiffSection } from '@/components/replay/ReplayViewer';

afterEach(cleanup);

/** A `/api/diff` response with one removed tool call, exact or approximate. */
function response(streams?: string[]) {
  const pair = { removed: true, tool_name: 'search', tool_call_id_a: 't1' };
  return {
    run_a_id: 'RUN-A',
    run_b_id: 'RUN-B',
    has_changes: true,
    ...(streams ? { approximate_alignment: streams } : {}),
    report: {
      run_a_id: 'RUN-A', run_b_id: 'RUN-B', env_changes: [], model_call_pairs: [],
      tool_call_pairs: [pair], output_changes: [], first_divergence: null,
      ...(streams ? { approximate_alignment: streams } : {}),
    },
  };
}

describe('approximate alignment', () => {
  it('is carried by the comparison, its slim copy and its verdict badge', () => {
    const c = buildAlignedComparison(response(['tool_calls']));
    expect(c.approximateStreams).toEqual(['tool_calls']);
    expect(buildAlignedComparison(slimDiffResponse(response(['tool_calls']))).approximateStreams).toEqual(['tool_calls']);
    expect(comparisonVerdict(c).label).toBe('1 difference · approximate');
  });

  it('is absent from an exact comparison', () => {
    const c = buildAlignedComparison(response());
    expect(c.approximateStreams).toEqual([]);
    expect(comparisonVerdict(c).label).toBe('1 difference');
  });

  it('is said in the aligned view', () => {
    render(<AlignedDiffView raw={response(['tool_calls'])} />);
    expect(screen.getByTestId('approximate-alignment')).toHaveTextContent(
      'Alignment approximate (tool calls)',
    );
  });

  it('is said in the structural diff', () => {
    render(<DiffSection report={adaptDiffReport(response(['model_calls', 'tool_calls']))} />);
    expect(screen.getByTestId('approximate-alignment')).toHaveTextContent(
      'Alignment approximate (model calls and tool calls)',
    );
  });

  it('says nothing on either view when the alignment is exact', () => {
    render(<AlignedDiffView raw={response()} />);
    render(<DiffSection report={adaptDiffReport(response())} />);
    expect(screen.queryByTestId('approximate-alignment')).toBeNull();
  });
});
