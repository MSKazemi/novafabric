/**
 * The structural diff's tool-call badge: a pair the server marks changed is shown
 * as changed, whichever part of the call changed. The server surfaces have the
 * same two cases in tests/test_diff_changed_tool_on_every_surface.py.
 */
import { cleanup, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { adaptDiffReport } from '@/components/dashboard/tabs/DiffTab';
import { DiffSection } from '@/components/replay/ReplayViewer';

afterEach(cleanup);

/** The one tool row of the structural diff for a `/api/diff` response with this pair. */
function toolRow(flags: Record<string, boolean>): HTMLElement {
  const pair = {
    changed: false, arguments_changed: false, result_changed: false, status_changed: false,
    tool_name: 'charge_card', tool_call_id_a: 't1', tool_call_id_b: 't1', ...flags,
  };
  render(<DiffSection report={adaptDiffReport({
    report: { run_a_id: 'RUN-A', run_b_id: 'RUN-B', env_changes: [], model_call_pairs: [], tool_call_pairs: [pair], output_changes: [] },
  })} />);
  const panel = screen.getByText('Tool calls').closest('details') as HTMLElement;
  return within(panel).getByRole('listitem');
}

describe('structural diff tool badge', () => {
  it('shows a pair whose arguments only changed as changed', () => {
    const row = toolRow({ changed: true, arguments_changed: true });
    expect(row).toHaveTextContent('~ changed');
    expect(row).not.toHaveTextContent('unchanged');
  });

  it('shows a pair whose status only changed as changed', () => {
    const row = toolRow({ changed: true, status_changed: true });
    expect(row).toHaveTextContent('~ changed');
    expect(row).not.toHaveTextContent('unchanged');
  });

  it('still names a result change, and an equal pair stays unchanged', () => {
    expect(toolRow({ changed: true, result_changed: true })).toHaveTextContent('~ result changed');
    cleanup();
    expect(toolRow({})).toHaveTextContent('= unchanged');
  });
});
