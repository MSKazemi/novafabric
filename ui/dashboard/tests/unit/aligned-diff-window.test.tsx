/**
 * Issue #270 — a bounded window of rows in the aligned table, for traces where
 * most pairs differ (differing pairs are not folded into "unchanged" gaps).
 *
 * What the window must not change: every differing pair is reachable with
 * Previous/Next and the arrow keys, focus lands on it and is never dropped, the
 * table tells a screen reader how many rows it really has, and the rows outside
 * the window are counted on screen instead of silently missing.
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import AlignedDiffView from '@/components/diff/AlignedDiffView';
import { WINDOW_ROWS, windowStartFor } from '@/components/diff/collapseRows';

afterEach(cleanup);

type Verdict = 'changed' | 'unchanged';

/** `total` model-call pairs; `verdict(i)` decides each, `divergence` names the server's first one. */
function response(total: number, verdict: (i: number) => Verdict = () => 'changed', divergence = 0) {
  return {
    run_a_id: 'RUN-A',
    run_b_id: 'RUN-B',
    report: {
      run_a_id: 'RUN-A', run_b_id: 'RUN-B', env_changes: [], tool_call_pairs: [], output_changes: [],
      model_call_pairs: Array.from({ length: total }, (_, i) => ({
        changed: verdict(i) === 'changed', response_changed: verdict(i) === 'changed',
        model_call_id_a: `MC-${i}`, model_call_id_b: `MC-${i}`,
      })),
      first_divergence: {
        index: divergence, index_a: divergence, index_b: divergence, stream: 'model_calls', event_type: 'model_call',
        reason: 'changed', aspects: ['response'], record_id_a: `MC-${divergence}`, record_id_b: `MC-${divergence}`,
        timeline: 'per_stream',
      },
    },
    summary: { changed: total, added: 0, removed: 0 },
    has_changes: true,
    skipped_malformed_lines: { a: { model_calls: 0, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } },
  };
}

const view = (raw: unknown) => render(<AlignedDiffView raw={raw} runA="RUN-A" runB="RUN-B" />);
const table = () => screen.getByRole('table', { name: /Model calls/ });
const mounted = () => Array.from(table().querySelectorAll<HTMLTableRowElement>('tbody tr[data-verdict]'));
const ids = () => mounted().map(r => r.cells[r.cells.length - 1].textContent);
const focused = () => (document.activeElement as HTMLElement).textContent ?? '';
const press = (key: string) => fireEvent.keyDown(document.activeElement!, { key });
const next = () => fireEvent.click(screen.getByRole('button', { name: 'Next difference' }));

describe('windowStartFor', () => {
  it('leaves the window where it is when the item is already in it', () => {
    expect(windowStartFor(100, 150, 1000, 200)).toBe(100);
  });

  it('centres an item that is outside, without running past either end', () => {
    expect(windowStartFor(0, 500, 1000, 200)).toBe(400);
    expect(windowStartFor(400, 10, 1000, 200)).toBe(0);
    expect(windowStartFor(0, 999, 1000, 200)).toBe(800);
  });

  it('starts at the top for a list that fits', () => {
    expect(windowStartFor(50, 3, 10, 200)).toBe(0);
  });
});

describe('aligned table window', () => {
  it('mounts one window of rows and still declares every row of the table', () => {
    view(response(2000));
    expect(mounted()).toHaveLength(WINDOW_ROWS);
    expect(table().getAttribute('aria-rowcount')).toBe('2001');
    expect(mounted()[0].getAttribute('aria-rowindex')).toBe('2');
    expect(mounted().at(-1)!.getAttribute('aria-rowindex')).toBe(String(WINDOW_ROWS + 1));
    expect(screen.getByText(/2000 aligned pairs: 2000 changed/)).toBeInTheDocument();
    expect(screen.getByText(`${2000 - WINDOW_ROWS} later rows are not drawn here (${2000 - WINDOW_ROWS} of them differ).`)).toBeInTheDocument();
    expect(screen.queryByText(/earlier rows? (is|are) not drawn/)).toBeNull();
  });

  it('draws a short table in full, with no earlier or later row', () => {
    view(response(30));
    expect(mounted()).toHaveLength(30);
    expect(screen.queryByText(/not drawn/)).toBeNull();
    expect(table().getAttribute('aria-rowcount')).toBe('31');
  });

  it('End and Home focus the last and first difference, whatever window they are in', () => {
    view(response(2000));
    next();
    press('End');
    expect(focused()).toContain('MC-1999');
    expect(screen.getByTestId('difference-announcement').textContent).toMatch(/Difference 2000 of 2000/);
    expect(mounted().at(-1)!.getAttribute('aria-rowindex')).toBe('2001');
    expect(mounted().length).toBeLessThanOrEqual(WINDOW_ROWS);

    press('Home');
    expect(focused()).toContain('MC-0');
    expect(ids()[0]).toBe('MC-0');
  });

  it('moves the window when the arrow keys step past its edge, keeping focus', () => {
    view(response(2000));
    next();
    press('End');
    press('Home');
    // Step down from the last mounted row.
    fireEvent.click(mounted().at(-1)!);
    expect(focused()).toContain(`MC-${WINDOW_ROWS - 1}`);
    press('ArrowDown');
    expect(focused()).toContain(`MC-${WINDOW_ROWS}`);
    expect(screen.getByTestId('difference-announcement').textContent).toMatch(new RegExp(`Difference ${WINDOW_ROWS + 1} of 2000`));
    press('ArrowUp');
    expect(focused()).toContain(`MC-${WINDOW_ROWS - 1}`);
  });

  it('pages earlier and later without dropping focus to the document', () => {
    view(response(WINDOW_ROWS * 2 + 10));
    const later = screen.getByRole('button', { name: `Show ${WINDOW_ROWS} later rows` });
    later.focus();
    fireEvent.click(later);
    expect(ids()[0]).toBe(`MC-${WINDOW_ROWS}`);
    expect(screen.getByText(new RegExp(`^${WINDOW_ROWS} earlier rows are not drawn`))).toBeInTheDocument();
    expect(document.activeElement).not.toBe(document.body);

    // The last page: the "later" button goes away with it.
    const last = screen.getByRole('button', { name: 'Show 10 later rows' });
    last.focus();
    fireEvent.click(last);
    expect(ids().at(-1)).toBe(`MC-${WINDOW_ROWS * 2 + 9}`);
    expect(screen.queryByRole('button', { name: /later rows/ })).toBeNull();
    expect(document.activeElement).not.toBe(document.body);

    fireEvent.click(screen.getByRole('button', { name: `Show ${WINDOW_ROWS} earlier rows` }));
    expect(ids().at(-1)).toContain('MC-');
    expect(mounted().length).toBeLessThanOrEqual(WINDOW_ROWS);
  });

  it('opens on the window that holds the first divergence', () => {
    view(response(2000, () => 'changed', 1500));
    const marked = mounted().filter(r => r.getAttribute('aria-current') === 'step');
    expect(marked).toHaveLength(1);
    expect(marked[0].textContent).toContain('MC-1500');
    fireEvent.click(screen.getByRole('button', { name: 'Go to first divergence' }));
    expect(focused()).toContain('MC-1500');
  });

  it('"Show only differences" counts the differing rows as the table and stays windowed', () => {
    view(response(3000, i => (i % 2 === 0 ? 'changed' : 'unchanged')));
    fireEvent.click(screen.getByRole('checkbox', { name: /show only differences/i }));
    expect(table().getAttribute('aria-rowcount')).toBe('1501');
    expect(mounted()).toHaveLength(WINDOW_ROWS);
    expect(mounted()[1].getAttribute('aria-rowindex')).toBe('3');
    next();
    press('End');
    expect(focused()).toContain('MC-2998');
  });

  it('keeps revealed unchanged pairs on screen when a gap near the window end is opened', () => {
    // Differences fill most of the window, then a long unchanged run.
    const head = WINDOW_ROWS - 3;
    view(response(head + 1000, i => (i < head ? 'changed' : 'unchanged')));
    fireEvent.click(screen.getByRole('button', { name: /hidden unchanged pairs/ }));
    expect(ids()).toContain(`MC-${head}`);
    expect(ids()).toContain(`MC-${head + 199}`);
    expect(mounted().length).toBeLessThanOrEqual(WINDOW_ROWS);
  });
});
