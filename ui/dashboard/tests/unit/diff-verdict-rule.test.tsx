/**
 * "No differences" or "identical" is said only for a comparison the server
 * completed and that found no change.
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import AlignedDiffView from '@/components/diff/AlignedDiffView';
import { buildAlignedComparison, comparisonVerdict } from '@/components/diff/alignedComparison';

const SAME = { changed: false, model_call_id_a: 'MC-1', model_call_id_b: 'MC-1' };

/** One unchanged model call; `top` sets the verdict fields, `report` the sections. */
function response(top: Record<string, unknown>, report: Record<string, unknown> = {}) {
  return {
    run_a_id: 'RUN-A',
    run_b_id: 'RUN-B',
    report: {
      run_a_id: 'RUN-A', run_b_id: 'RUN-B', env_changes: [], model_call_pairs: [SAME],
      tool_call_pairs: [], output_changes: [], first_divergence: null, ...report,
    },
    ...top,
  };
}

const ENV_CHANGE = { env_changes: [{ field: 'python', before: '3.12', after: '3.13' }] };
const CLAIM = /identical|no differences/i;

function view(raw: unknown) {
  const { container } = render(<AlignedDiffView raw={raw} />);
  fireEvent.click(screen.getByRole('checkbox', { name: 'Show only differences' }));
  return container;
}

afterEach(cleanup);

describe('the verdict wording', () => {
  it.each([
    ['complete', { has_changes: true, complete: true }],
    ['not complete', { has_changes: true, complete: false }],
    ['not complete and approximate', { has_changes: true, complete: false, approximate_alignment: ['model_calls'] }],
    ['from a server without `complete`', { has_changes: true }],
  ])('never says "identical" or "no differences" when the runs changed (%s)', (_name, top) => {
    expect(view(response(top, ENV_CHANGE)).textContent).not.toMatch(CLAIM);
  });

  it('does not say "no differences" for a comparison that is not complete', () => {
    const raw = response({ has_changes: false, complete: false });
    expect(view(raw).textContent).toContain('Comparison incomplete');
    expect(screen.queryByText(/^No differences/)).toBeNull();
    expect(comparisonVerdict(buildAlignedComparison(raw)).kind).toBe('incomplete');
  });

  // An older server sends no `complete`: the earlier behaviour is kept.
  it('follows has_changes when `complete` is absent', () => {
    const raw = response({ has_changes: false });
    expect(view(raw).textContent).toContain('No differences: the server found no changed');
    expect(comparisonVerdict(buildAlignedComparison(raw))).toEqual({ kind: 'no_differences', label: 'no differences' });
  });

  it('does not say a stream has no differences when record lines were skipped', () => {
    const raw = response({ has_changes: false, skipped_malformed_lines: { a: { model_calls: 1 } } });
    expect(view(raw).textContent).not.toContain('No differences in this stream');
  });
});
