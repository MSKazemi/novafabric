/**
 * The trace tabs with thousands of calls: only the rows in view are in the
 * page, and what drawing every row gave for free still works — keyboard
 * movement, finding text, screen-reader row counts, the selected row and the
 * shared `?event=` selection.
 *
 * jsdom has no layout, so the box counts as 600px high here. Real scrolling
 * and measured heights are checked by tests/e2e/trace-scale.spec.ts.
 */
import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { FullCapsule } from '@/lib/api';
import ConversationThread from '@/components/capsule/ConversationThread';
import TraceView from '@/components/capsule/TraceView';
import TraceWaterfall, { type TraceSync } from '@/components/capsule/TraceWaterfall';
import { matchingRows, rowForKey, stepMatch, withKept } from '@/components/capsule/rowFind';
import { firstFailureTarget, traceSelection } from '@/components/dashboard/tabs/runs/traceSync';

const T0 = Date.UTC(2026, 11, 2, 10, 0, 0);

/** One root span and `n` tool calls; call `failed` is the only one that failed. */
function capsuleOf(n: number, failed = n - 10): FullCapsule {
  return {
    run_id: 'R1', capsule_path: '/c/R1', manifest: { run_id: 'R1', tool_call_count: n },
    trace: [{ span_id: 'S0', name: 'nova.capture', duration_ms: n * 10, started_at: new Date(T0).toISOString() }],
    lineage: [], assets: [], inputs: [], outputs: [], model_calls: [],
    tool_calls: Array.from({ length: n }, (_, k) => ({
      tool_call_id: `T${k}`, tool_name: `tool_${k}`, duration_ms: 5,
      started_at: new Date(T0 + k * 10).toISOString(),
      status: k === failed ? 'error' : 'success',
      arguments: { path: `file-${k}.txt` },
    })),
  } as unknown as FullCapsule;
}

function syncFor(capsule: FullCapsule, key: string, over: Partial<TraceSync> = {}): TraceSync {
  const sel = traceSelection(capsule, key);
  return {
    rows: sel.rows, selectedKey: key, selectedParentSpanId: sel.selectedParentSpanId,
    notDrawn: sel.notDrawn, onSelect: vi.fn(), onOpenDetail: vi.fn(), ...over,
  };
}

const keyOf = (capsule: FullCapsule, k: number) =>
  traceSelection(capsule, '').rows.get(capsule.tool_calls[k] as object)!.key;

const waterfall = (capsule: FullCapsule, sync?: TraceSync) => (
  <TraceWaterfall trace={capsule.trace} modelCalls={capsule.model_calls} toolCalls={capsule.tool_calls} sync={sync} />
);
const thread = (capsule: FullCapsule, sync?: TraceSync) => (
  <ConversationThread modelCalls={capsule.model_calls} toolCalls={capsule.tool_calls} sync={sync} />
);

const drawnRows = () => screen.getAllByRole('listitem');
const rowAt = (index: number) => document.querySelector<HTMLElement>(`[data-index="${index}"]`);
const focusedRow = () => document.activeElement?.closest<HTMLElement>('[data-index]')?.dataset.index;
const press = (key: string) => fireEvent.keyDown(document.activeElement!, { key });

describe('row window rules', () => {
  it('finds rows by text and goes round at both ends', () => {
    const hits = matchingRows(['alpha', 'beta', 'alphabet'], ' ALPHA ');
    expect(hits).toEqual([0, 2]);
    expect(matchingRows(['alpha'], '  ')).toEqual([]);
    expect(stepMatch(hits, 0, 1)).toBe(2);
    expect(stepMatch(hits, 2, 1)).toBe(0);
    expect(stepMatch(hits, 0, -1)).toBe(2);
    expect(stepMatch(hits, 1, -1)).toBe(0);
    expect(stepMatch([], 0, 1)).toBe(-1);
  });

  it('moves by row, page and end, and stops at the ends', () => {
    expect(rowForKey('ArrowDown', 4, 10, 3)).toBe(5);
    expect(rowForKey('ArrowUp', 0, 10, 3)).toBe(0);
    expect(rowForKey('PageDown', 8, 10, 3)).toBe(9);
    expect(rowForKey('PageUp', 8, 10, 3)).toBe(5);
    expect(rowForKey('Home', 8, 10, 3)).toBe(0);
    expect(rowForKey('End', 0, 10, 3)).toBe(9);
    expect(rowForKey('a', 0, 10, 3)).toBeNull();
  });

  it('keeps chosen rows drawn, in order and once', () => {
    expect(withKept([4, 5, 6], [900, 5, -1, 0, 1000], 1000)).toEqual([0, 4, 5, 6, 900]);
  });
});

describe.each([
  ['Waterfall', waterfall, 1],
  ['Thread', thread, 0],
] as const)('%s with 5,000 calls', (_name, view, offset) => {
  const capsule = capsuleOf(5000);

  it('draws the rows in view and says each one\'s place in the whole list', () => {
    render(view(capsule, syncFor(capsule, '')));
    const rows = drawnRows();
    expect(rows.length).toBeGreaterThan(3);
    expect(rows.length).toBeLessThan(60);
    expect(rows[0]).toHaveAttribute('aria-posinset', '1');
    for (const row of rows) expect(row).toHaveAttribute('aria-setsize', String(5000 + offset));
  });

  it('draws and marks a selected call far down, and moves focus to it when asked', () => {
    const onFocused = vi.fn();
    render(view(capsule, syncFor(capsule, keyOf(capsule, 4000), { focusSelected: true, onFocused })));
    const current = document.querySelector<HTMLElement>('[aria-current="true"]')!;
    expect(current.closest('[data-index]')).toHaveAttribute('data-index', String(4000 + offset));
    expect(document.activeElement).toBe(current);
    expect(onFocused).toHaveBeenCalledTimes(1);
  });

  it('follows a selection made elsewhere', () => {
    const { rerender } = render(view(capsule, syncFor(capsule, keyOf(capsule, 3))));
    rerender(view(capsule, syncFor(capsule, keyOf(capsule, 4500))));
    expect(rowAt(4500 + offset)!.querySelector('[aria-current="true"]')).not.toBeNull();
    expect(screen.getByText(/tool call tool_4500 selected\./)).toBeInTheDocument();
  });

  it('is one Tab stop, and keys reach rows that were not drawn', () => {
    render(view(capsule, syncFor(capsule, '')));
    const stops = () => new Set([...screen.getByRole('list').querySelectorAll('[tabindex="0"]')]
      .map(el => el.closest<HTMLElement>('[data-index]')!.dataset.index));
    expect([...stops()]).toEqual(['0']);
    rowAt(0)!.querySelector<HTMLElement>('button')!.focus();
    press('ArrowDown');
    expect(focusedRow()).toBe('1');
    const last = String(4999 + offset);
    expect(rowAt(4999 + offset)).toBeNull();
    press('End');
    expect(focusedRow()).toBe(last);
    expect([...stops()]).toEqual([last]);
    press('ArrowUp');
    expect(focusedRow()).toBe(String(4998 + offset));
    press('Home');
    expect(focusedRow()).toBe('0');
  });

  it('finds a call that is not drawn, without changing the selection', () => {
    const sync = syncFor(capsule, '');
    render(view(capsule, sync));
    const box = screen.getByRole('searchbox', { name: 'Find in trace' });
    const status = screen.getByTestId('trace-find-status');
    fireEvent.change(box, { target: { value: 'TOOL_432' } });
    // tool_432 and tool_4320 to tool_4329
    expect(status).toHaveTextContent('1 of 11');
    expect(rowAt(432 + offset)).toHaveAttribute('data-found', 'true');
    fireEvent.keyDown(box, { key: 'Enter' });
    expect(status).toHaveTextContent(`2 of 11: tool call tool_4320, row ${4321 + offset} of ${5000 + offset}`);
    expect(rowAt(4320 + offset)).toHaveAttribute('data-found', 'true');
    fireEvent.keyDown(box, { key: 'Enter', shiftKey: true });
    expect(status).toHaveTextContent('1 of 11');
    fireEvent.click(screen.getByRole('button', { name: 'Previous match' }));
    expect(status).toHaveTextContent('11 of 11');
    // Tab from the box goes on to the found row.
    expect(rowAt(4329 + offset)!.querySelector('button')).toHaveAttribute('tabindex', '0');
    expect(sync.onSelect).not.toHaveBeenCalled();
    fireEvent.change(box, { target: { value: 'no such call' } });
    expect(status).toHaveTextContent('No row matches.');
    expect(screen.getByRole('button', { name: 'Next match' })).toBeDisabled();
  });

  it('works without a shared selection', () => {
    render(view(capsule));
    expect(drawnRows().length).toBeLessThan(60);
    (rowAt(0)!.querySelector<HTMLElement>('button') ?? rowAt(0)!).focus();
    press('End');
    expect(focusedRow()).toBe(String(4999 + offset));
  });
});

describe('trace tabs around the window', () => {
  it('draws a short trace whole, with no find box', () => {
    const capsule = capsuleOf(150);
    render(waterfall(capsule, syncFor(capsule, '')));
    expect(screen.getAllByRole('button', { name: /^tool call tool_/ })).toHaveLength(150);
    expect(screen.queryByRole('searchbox')).toBeNull();
    expect(screen.queryByRole('list')).toBeNull();
  });

  it('keeps focus on the toggle when the root is collapsed, and says what is not searched', () => {
    const capsule = capsuleOf(300);
    render(waterfall(capsule, syncFor(capsule, '')));
    const toggle = screen.getByRole('button', { name: 'collapse' });
    toggle.focus();
    fireEvent.click(toggle);
    expect(drawnRows()).toHaveLength(1);
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'expand' }));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'tool_7' } });
    expect(screen.getByTestId('trace-find-status')).toHaveTextContent('No row matches. (300 rows in collapsed spans not searched)');
  });

  it('opens a collapsed root for a new selection', () => {
    const capsule = capsuleOf(300);
    const { rerender } = render(waterfall(capsule, syncFor(capsule, '')));
    fireEvent.click(screen.getByRole('button', { name: 'collapse' }));
    rerender(waterfall(capsule, syncFor(capsule, keyOf(capsule, 250))));
    expect(rowAt(251)!.querySelector('[aria-current="true"]')).not.toBeNull();
  });

  it('finds arguments in the Thread', () => {
    const capsule = capsuleOf(300);
    render(thread(capsule, syncFor(capsule, '')));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'file-222.txt' } });
    expect(within(rowAt(222)!).getByText('tool_222')).toBeInTheDocument();
  });

  it('jumps to a first failure that is far down', () => {
    const capsule = capsuleOf(5000);
    const failed = keyOf(capsule, 4990);
    const view = (key: string) => (
      <TraceView
        trace={capsule.trace} modelCalls={capsule.model_calls} toolCalls={capsule.tool_calls}
        sync={syncFor(capsule, key, { firstFailure: firstFailureTarget(capsule) })}
      />
    );
    const { rerender } = render(view(''));
    fireEvent.click(screen.getByRole('button', { name: 'Jump to first failure' }));
    rerender(view(failed));
    expect(focusedRow()).toBe('4991');
  });
});
