/**
 * Issue #270 — the structural diff's model-call and tool-call lists on long runs.
 *
 * - A list of up to 200 pairs is shown in full, as before.
 * - A longer list names its differing pairs only, 200 at a time, and says how
 *   many unchanged pairs it leaves out. It never reads as "no changes" or
 *   "identical" because of what it left out.
 */
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { DiffSection } from '@/components/replay/ReplayViewer';
import type { DiffReport } from '@/lib/fixtures';

afterEach(cleanup);

type ToolPair = DiffReport['sections']['tool_calls']['pairs'][number];

function report(models: number, changedModels: (i: number) => boolean, tools: ToolPair[] = []): DiffReport {
  const pairs = Array.from({ length: models }, (_, i) => ({
    index: i, a_call_id: `MC-${i}`, b_call_id: `MC-${i}`,
    changes: changedModels(i) ? [{ field: 'response', before: 'run A', after: 'run B', severity: 'major' }] : [],
  }));
  const changed = pairs.filter(p => p.changes.length > 0).length;
  return {
    schema_version: '0.1.0', run_a_id: 'RUN-A', run_b_id: 'RUN-B',
    summary: { changed, added: 0, removed: 0 },
    sections: {
      environment: { changes: [] },
      model_calls: { aligned: models, changed, added: 0, removed: 0, pairs },
      tool_calls: { aligned: tools.length, changed: tools.filter(t => t.changed).length, added: 0, removed: 0, pairs: tools },
      outputs: { changes: [] },
    },
  };
}

const modelRows = () => screen.queryAllByText(/^model_call\[\d+\]$/);
const more = () => screen.queryByRole('button', { name: /^Show \d+ more/ });

describe('structural diff model calls', () => {
  it('lists a short run in full, unchanged pairs included', () => {
    render(<DiffSection report={report(200, i => i === 3)} />);
    expect(modelRows()).toHaveLength(200);
    expect(screen.queryByText(/not listed/)).toBeNull();
    expect(more()).toBeNull();
  });

  it('lists only the differing pairs of a long run and says what it left out', () => {
    render(<DiffSection report={report(1000, i => i % 400 === 7)} />);
    expect(modelRows().map(e => e.textContent)).toEqual(['model_call[7]', 'model_call[407]', 'model_call[807]']);
    expect(screen.getByText('997 unchanged pairs are not listed here; the counts above include them.')).toBeInTheDocument();
    expect(screen.queryByText('no changes')).toBeNull();
    expect(more()).toBeNull();
  });

  it('opens the differing pairs of a long run 200 at a time', () => {
    render(<DiffSection report={report(1000, i => i % 2 === 0)} />);
    expect(modelRows()).toHaveLength(200);
    fireEvent.click(screen.getByRole('button', { name: 'Show 200 more (200 of 500 differing pairs shown)' }));
    expect(modelRows()).toHaveLength(400);
    fireEvent.click(screen.getByRole('button', { name: 'Show 100 more (400 of 500 differing pairs shown)' }));
    expect(modelRows()).toHaveLength(500);
    expect(more()).toBeNull();
  });

  it('does not call a long run with no differing model call identical', () => {
    render(<DiffSection report={report(1000, () => false)} />);
    expect(modelRows()).toHaveLength(0);
    expect(screen.getByText('1000 unchanged pairs are not listed here; the counts above include them.')).toBeInTheDocument();
    expect(screen.queryByText(/identical|no changes/i)).toBeNull();
  });

  it('starts again at 200 for another pair of runs', () => {
    const { rerender } = render(<DiffSection report={report(1000, i => i % 2 === 0)} />);
    fireEvent.click(more()!);
    rerender(<DiffSection report={{ ...report(1000, i => i % 2 === 0), run_b_id: 'RUN-C' }} />);
    expect(modelRows()).toHaveLength(200);
  });
});

describe('structural diff tool calls', () => {
  const tool = (i: number, extra: Partial<ToolPair>): ToolPair => ({ tool_name: `tool-${i}`, ...extra });
  const panel = () => screen.getByText('Tool calls').closest('details') as HTMLElement;

  it('bounds a long list the same way', () => {
    const tools = Array.from({ length: 900 }, (_, i) => tool(i, i % 3 === 0 ? { changed: true, result_changed: true } : {}));
    render(<DiffSection report={report(0, () => false, tools)} />);
    expect(within(panel()).getAllByRole('listitem')).toHaveLength(200);
    expect(within(panel()).getByText('600 unchanged pairs are not listed here; the counts above include them.')).toBeInTheDocument();
    fireEvent.click(within(panel()).getByRole('button', { name: 'Show 100 more (200 of 300 differing pairs shown)' }));
    expect(within(panel()).getAllByRole('listitem')).toHaveLength(300);
  });
});
