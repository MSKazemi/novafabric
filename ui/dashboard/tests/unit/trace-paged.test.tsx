/**
 * The Trace view with only the first records of a run loaded: every count and
 * every empty result says so, and the focus, the selection and the search go on
 * when more is loaded. Reading the parts is in run-records-in-parts.test.tsx.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { FullCapsule } from '@/lib/api';
import TraceView from '@/components/capsule/TraceView';
import { rowOfKey, uniqueKeys } from '@/components/capsule/rowFind';
import { traceTotals } from '@/components/dashboard/tabs/runs/runPages';
import { firstFailureTarget, traceSelection } from '@/components/dashboard/tabs/runs/traceSync';

const T0 = Date.UTC(2026, 0, 1);
const at = (ms: number) => new Date(T0 + ms).toISOString();
const MODELS = 900;
const TOOLS = 300;

/** Tool calls run late: calls of the next part of the model calls come before them. */
function capsuleTo(limit: number, spans: Record<string, unknown>[] = [{ span_id: 'S0', name: 'root', duration_ms: 9_000, started_at: at(0) }], spanTotal = spans.length): FullCapsule {
  const models = Array.from({ length: MODELS }, (_, k) => ({
    model_call_id: `M${k}`, 'gen_ai.request.model': `model_${k}`, status: 'success', started_at: at(k * 10), duration_ms: 5,
  }));
  const tools = Array.from({ length: TOOLS }, (_, k) => ({
    tool_call_id: `T${k}`, tool_name: 'late_tool', status: k === 5 ? 'error' : 'success', started_at: at(9_000 + k), duration_ms: 1,
  }));
  return {
    run_id: 'R', capsule_path: '/c/R', manifest: { run_id: 'R' }, trace: spans,
    model_calls: models.slice(0, limit), transport_model_calls: [], tool_calls: tools.slice(0, limit),
    lineage: [], assets: [], inputs: [], outputs: [],
    page: { offset: 0, limit, totals: { trace: spanTotal, model_calls: MODELS, transport_model_calls: 0, tool_calls: TOOLS, lineage: 0, assets: 0 } },
  };
}

function view(capsule: FullCapsule, key = '', load = vi.fn()) {
  const sel = traceSelection(capsule, key);
  const totals = traceTotals(capsule);
  return (
    <TraceView
      trace={capsule.trace} modelCalls={capsule.model_calls} toolCalls={capsule.tool_calls}
      part={totals ? { totals, more: { load, loading: false, error: null } } : undefined}
      sync={{
        rows: sel.rows, selectedKey: key, selectedParentSpanId: null, notDrawn: sel.notDrawn,
        onSelect: vi.fn(), firstFailure: firstFailureTarget(capsule),
      }}
    />
  );
}
const focusedRow = () => document.activeElement?.closest<HTMLElement>('[data-index]')?.dataset.index;
const press = (key: string) => fireEvent.keyDown(document.activeElement!, { key });

describe('row keys', () => {
  it('are unique, and find a row that moved or stay near one that is gone', () => {
    expect(uniqueKeys(['a', 'b', 'a'])).toEqual(['a', 'b', 'a~~1']);
    expect(rowOfKey(['x', 'a', 'b'], { row: 0, key: 'a' })).toBe(1);
    expect(rowOfKey(['x', 'y'], { row: 9, key: 'gone' })).toBe(1);
    expect(rowOfKey([], { row: 0, key: '' })).toBe(0);
  });
});

describe('a trace that is loaded in part', () => {
  it('says how many of how many in every tab, and loads more on request', () => {
    const load = vi.fn();
    render(view(capsuleTo(250), '', load));
    const notice = screen.getByTestId('trace-part');
    expect(notice).toHaveTextContent('Showing the first 250 of 900 model calls and the first 250 of 300 tool calls.');
    expect(screen.getByText('models: 250 of 900 loaded')).toBeInTheDocument();
    expect(screen.getByText('501 rows loaded')).toBeInTheDocument();
    expect(screen.getByText('Loaded tool calls only:')).toBeInTheDocument();
    expect(screen.getByText('Of the calls loaded:')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }));
    expect(load).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'Thread' }));
    expect(screen.getByText('500 rows loaded')).toBeInTheDocument();
    expect(screen.getByTestId('trace-part')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Swimlane' }));
    expect(screen.getByText('tools: 250 of 300 loaded')).toBeInTheDocument();
    expect(screen.getByText(/wall-clock of the calls loaded/)).toBeInTheDocument();
  });

  it('says nothing of parts when the run is whole', () => {
    render(view(capsuleTo(1_000)));
    expect(screen.queryByTestId('trace-part')).toBeNull();
    expect(screen.getByText('models: 900')).toBeInTheDocument();
    expect(screen.getByText('1201 rows')).toBeInTheDocument();
    expect(screen.queryByText('Of the calls loaded:')).toBeNull();
  });

  it.each([['Waterfall', 1], ['Thread', 0]] as const)('%s: keeps the focused call, the selection and the search when more is loaded', (tab, offset) => {
    const key = 'tool:T5';
    const { rerender } = render(view(capsuleTo(250), key));
    fireEvent.click(screen.getByRole('button', { name: tab }));
    const find = screen.getByRole('searchbox', { name: 'Find in trace' });
    fireEvent.change(find, { target: { value: 'model_70' } });
    expect(screen.getByTestId('trace-find-status')).toHaveTextContent('1 of 1');
    fireEvent.change(find, { target: { value: 'model_700' } });
    expect(screen.getByTestId('trace-find-status')).toHaveTextContent('No loaded row matches. (calls that are not loaded are not searched)');

    const selected = document.querySelector<HTMLElement>('[aria-current="true"]')!;
    selected.focus();
    expect(focusedRow()).toBe(String(255 + offset));
    // 650 model calls are put before the focused tool call.
    rerender(view(capsuleTo(1_000), key));
    expect(document.activeElement).toBe(selected);
    expect(selected).toHaveAttribute('aria-current', 'true');
    expect(focusedRow()).toBe(String(905 + offset));
    press('ArrowDown');
    expect(focusedRow()).toBe(String(906 + offset));
    expect(screen.getByTestId('trace-find-status')).toHaveTextContent('1 matching rows');
    expect(screen.getByTestId('trace-load-note')).toHaveTextContent('All calls loaded.');
  });

  it('does not say that there is no root span while spans are not loaded', () => {
    const orphan = [{ span_id: 'S1', parent_span_id: 'S0', name: 'child' }];
    const capsule = capsuleTo(250, orphan, 4_000);
    render(view(capsule, 'tool:T5'));
    expect(screen.getByText(/The root span is not among the trace spans loaded so far \(1 of 4,000 loaded\)/)).toBeInTheDocument();
    expect(screen.getByTestId('trace-not-drawn')).toHaveTextContent('not among the spans loaded so far');
    fireEvent.click(screen.getByRole('button', { name: 'Thread' }));
    expect(screen.queryByTestId('thread-not-drawn')).toBeNull();
  });
});
