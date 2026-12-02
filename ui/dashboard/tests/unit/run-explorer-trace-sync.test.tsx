/**
 * Issue #268, second slice — synchronized selection between the Events view
 * and the Trace view's waterfall.
 *
 * Acceptance criteria pinned here:
 * - A waterfall row is matched to its event by record identity, so duplicate
 *   ids (`~n`) and missing ids (`#index`) map to the exact `?event=` key; HTTP
 *   transport attempts have no row.
 * - The selected event's row is highlighted (`aria-current`), scrolled into
 *   view, and announced politely; focus is not moved.
 * - Selecting a call in the waterfall selects the same event key; "Open in
 *   Events" opens its detail. Without a sync prop the waterfall stays read-only.
 * - A selected event the waterfall cannot draw says why (transport attempt, no
 *   root span, not in this capsule) instead of highlighting another row.
 * - A call with no recorded start time is listed last with no bar and is
 *   marked as such; a call with no recorded status is "outcome unknown".
 * - The selected span's recorded parent is marked, not claimed as a cause.
 * - From the Events detail, "Show in trace" keeps the key and opens the Trace view.
 * - A not-drawn selection is announced exactly once (the live region; the
 *   visible note is not a second live region).
 * - "Open in Events" / "Show in trace" move focus to the opened view's
 *   selection (and scroll it into view) instead of dropping it to <body>; a
 *   plain load of either view takes no focus.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { FullCapsule, RunSummary } from '@/lib/api';
import TraceWaterfall, { traceRowId, type TraceSync } from '@/components/capsule/TraceWaterfall';
import TraceView from '@/components/capsule/TraceView';
import RunInspector from '@/components/dashboard/tabs/runs/RunInspector';
import EventInspector from '@/components/dashboard/tabs/runs/EventInspector';
import { buildRunEvents } from '@/components/dashboard/tabs/runs/eventModel';
import {
  NOT_DRAWN_NO_ROOT, NOT_DRAWN_TRANSPORT, traceHasRootSpan, traceRowEvents, traceSelection,
} from '@/components/dashboard/tabs/runs/traceSync';

const T = (ms: number) => new Date(Date.UTC(2026, 11, 2, 10, 0, 0) + ms).toISOString();

const ROOT_SPAN = { span_id: 'S0', name: 'nova.capture', duration_ms: 3000, started_at: T(0) };
const CHILD_SPAN = { span_id: 'S1', parent_span_id: 'S0', name: 'agent.step', duration_ms: 1500, started_at: T(500) };

function makeCapsule(over: Record<string, unknown> = {}): FullCapsule {
  return {
    run_id: 'R1', capsule_path: '/c/R1',
    manifest: { run_id: 'R1', tool_call_count: 2 },
    trace: [ROOT_SPAN, CHILD_SPAN], lineage: [], assets: [], inputs: [], outputs: [],
    model_calls: [
      { model_call_id: 'M1', started_at: T(0), duration_ms: 50, status: 'success',
        'gen_ai.request.model': 'gpt-x', parent_span_id: 'S1' },
    ],
    transport_model_calls: [
      { model_call_id: 'W1', started_at: T(10), status: 'error', endpoint: 'https://api.example/v1',
        extensions: { 'io.novafabric.record_role': 'transport', 'io.novafabric.logical_call_id': 'M1' } },
    ],
    tool_calls: [
      { tool_call_id: 'T1', started_at: T(1000), duration_ms: 20, status: 'success', tool_name: 'read_file', parent_span_id: 'S1' },
      { tool_call_id: 'T2', started_at: T(2000), duration_ms: 30, status: 'timeout', tool_name: 'send_email' },
    ],
    ...over,
  } as unknown as FullCapsule;
}

const run: RunSummary = {
  run_id: 'R1', status: 'failure', created_at: T(0), finished_at: T(3000), duration_ms: 3000,
  exit_code: 1, model_call_count: 1, tool_call_count: 2, mutating_tool_count: 0,
  command: ['python', 'agent.py'], novafabric_version: '0.110.0', capsule_path: '/c/R1',
};

function syncFor(capsule: FullCapsule, key: string, over: Partial<TraceSync> = {}): TraceSync {
  const sel = traceSelection(capsule, key);
  return {
    rows: sel.rows,
    selectedKey: key,
    selectedParentSpanId: sel.selectedParentSpanId,
    notDrawn: sel.notDrawn,
    onSelect: vi.fn(),
    onOpenDetail: vi.fn(),
    ...over,
  };
}

function renderWaterfall(capsule: FullCapsule, sync?: TraceSync) {
  return render(
    <TraceWaterfall trace={capsule.trace} modelCalls={capsule.model_calls} toolCalls={capsule.tool_calls} sync={sync} />,
  );
}

const originalScroll = Element.prototype.scrollIntoView;
let scrollSpy: ReturnType<typeof vi.fn>;
beforeEach(() => {
  scrollSpy = vi.fn();
  Element.prototype.scrollIntoView = scrollSpy as unknown as Element['scrollIntoView'];
});
afterEach(() => {
  Element.prototype.scrollIntoView = originalScroll;
});

describe('trace sync model', () => {
  it('maps each drawn call record to its exact event key and leaves transport attempts out', () => {
    const c = makeCapsule({
      tool_calls: [
        { tool_call_id: 'D', started_at: T(1), status: 'success', tool_name: 'a' },
        { tool_call_id: 'D', started_at: T(2), status: 'success', tool_name: 'b' },
        { started_at: T(3), status: 'success', tool_name: 'no_id' },
      ],
    });
    const rows = traceRowEvents(buildRunEvents(c));
    const tools = c.tool_calls as object[];
    expect(rows.get(tools[0])?.key).toBe('tool:D');
    expect(rows.get(tools[1])?.key).toBe('tool:D~1');
    expect(rows.get(tools[2])?.key).toBe('tool:#2');
    expect(rows.get((c.model_calls as object[])[0])?.key).toBe('model:M1');
    expect(rows.has((c.transport_model_calls as object[])[0])).toBe(false);
  });

  it('selects nothing for an empty key', () => {
    const sel = traceSelection(makeCapsule(), '');
    expect(sel.selected).toBeNull();
    expect(sel.notDrawn).toBeNull();
  });

  it('says a transport attempt is not drawn', () => {
    expect(traceSelection(makeCapsule(), 'transport:W1').notDrawn).toBe(NOT_DRAWN_TRANSPORT);
  });

  it('says nothing is drawn without a root span', () => {
    const c = makeCapsule({ trace: [CHILD_SPAN] });
    expect(traceHasRootSpan(c.trace)).toBe(false);
    expect(traceSelection(c, 'tool:T1').notDrawn).toBe(NOT_DRAWN_NO_ROOT);
  });

  it('says when the key is not in this capsule', () => {
    const sel = traceSelection(makeCapsule(), 'tool:NOPE');
    expect(sel.selected).toBeNull();
    expect(sel.notDrawn).toContain('not in this run');
  });

  it('carries the selected event\'s recorded parent span', () => {
    expect(traceSelection(makeCapsule(), 'tool:T1').selectedParentSpanId).toBe('S1');
  });
});

describe('TraceWaterfall synchronized selection', () => {
  it('highlights, scrolls to and announces the selected call without moving focus', () => {
    const c = makeCapsule();
    const before = document.activeElement;
    renderWaterfall(c, syncFor(c, 'tool:T2'));
    const row = document.getElementById(traceRowId('tool:T2'));
    expect(row).toHaveAttribute('data-selected', 'true');
    const btn = screen.getByRole('button', { name: /tool call send_email, failed/ });
    expect(btn).toHaveAttribute('aria-current', 'true');
    expect(scrollSpy).toHaveBeenCalledTimes(1);
    expect(scrollSpy.mock.contexts[0]).toBe(row);
    expect(screen.getByText('Trace: tool call send_email selected.')).toBeInTheDocument();
    expect(document.activeElement).toBe(before);
    // Only one row is selected.
    expect(document.querySelectorAll('[data-selected="true"]')).toHaveLength(1);
  });

  it('selects the clicked call by its event key and opens it in Events', async () => {
    const user = userEvent.setup();
    const c = makeCapsule();
    const sync = syncFor(c, 'tool:T2');
    renderWaterfall(c, sync);
    await user.click(screen.getByRole('button', { name: /model call gpt-x, ok/ }));
    expect(sync.onSelect).toHaveBeenCalledWith('model:M1');
    await user.click(screen.getByRole('button', { name: 'Open in Events' }));
    expect(sync.onOpenDetail).toHaveBeenCalledWith('tool:T2');
  });

  it('marks the selected event\'s recorded parent span', () => {
    const c = makeCapsule();
    renderWaterfall(c, syncFor(c, 'tool:T1'));
    expect(screen.getByText('parent of selected')).toBeInTheDocument();
  });

  it('says why a selected transport attempt is not drawn and highlights nothing', async () => {
    const user = userEvent.setup();
    const c = makeCapsule();
    const sync = syncFor(c, 'transport:W1');
    renderWaterfall(c, sync);
    const note = screen.getByTestId('trace-not-drawn');
    expect(note).toHaveTextContent(NOT_DRAWN_TRANSPORT);
    // Exactly one announcement: the polite live region, not also a role=status note.
    expect(note).not.toHaveAttribute('role');
    expect(note.closest('[aria-live],[role="status"],[role="alert"]')).toBeNull();
    const live = [...document.querySelectorAll('[aria-live],[role="status"],[role="alert"]')]
      .filter(el => (el.textContent ?? '').includes(NOT_DRAWN_TRANSPORT));
    expect(live).toHaveLength(1);
    expect(live[0]).toHaveAttribute('aria-live', 'polite');
    expect(document.querySelectorAll('[data-selected="true"]')).toHaveLength(0);
    await user.click(within(note).getByRole('button', { name: 'Open it in Events' }));
    expect(sync.onOpenDetail).toHaveBeenCalledWith('transport:W1');
  });

  it('says why nothing is drawn when the capsule has no root span', () => {
    const c = makeCapsule({ trace: [] });
    renderWaterfall(c, syncFor(c, 'tool:T1'));
    expect(screen.getByTestId('trace-not-drawn')).toHaveTextContent(NOT_DRAWN_NO_ROOT);
    expect(screen.getByText('No trace spans recorded in this capsule.')).toBeInTheDocument();
  });

  it('lists a call without a start time last, with no bar, and an absent status as unknown', () => {
    const c = makeCapsule({
      tool_calls: [
        { tool_call_id: 'U', tool_name: 'untimed_tool' },
        { tool_call_id: 'T1', started_at: T(1000), duration_ms: 20, status: 'success', tool_name: 'read_file' },
      ],
    });
    renderWaterfall(c, syncFor(c, ''));
    const buttons = screen.getAllByRole('button').filter(b => /call/.test(b.getAttribute('aria-label') ?? ''));
    expect(buttons.at(-1)).toHaveAccessibleName('tool call untimed_tool, outcome unknown, start time not recorded');
    expect(screen.getByText('start time not recorded')).toBeInTheDocument();
    expect(screen.getByTestId('trace-untimed')).toHaveTextContent('1 call has no recorded start time');
    expect(document.querySelectorAll('[data-selected="true"]')).toHaveLength(0);
  });

  it('focuses the selected call once when opened from Events, without a second announcement', () => {
    const c = makeCapsule();
    const onFocused = vi.fn();
    renderWaterfall(c, syncFor(c, 'tool:T2', { focusSelected: true, onFocused }));
    expect(document.activeElement).toBe(screen.getByRole('button', { name: /tool call send_email, failed/ }));
    expect(onFocused).toHaveBeenCalledTimes(1);
    expect(scrollSpy).toHaveBeenCalledTimes(1);
    expect(screen.queryByText('Trace: tool call send_email selected.')).toBeNull();
  });

  it('stays read-only without a sync prop', () => {
    const c = makeCapsule();
    renderWaterfall(c);
    expect(screen.queryByRole('button', { name: /tool call/ })).toBeNull();
    expect(screen.queryByTestId('trace-sync-help')).toBeNull();
    expect(screen.getByText(/send_email/)).toBeInTheDocument();
  });

  it('carries the selection into the Thread tab (third slice: it follows it)', async () => {
    const user = userEvent.setup();
    const c = makeCapsule();
    render(<TraceView trace={c.trace} modelCalls={c.model_calls} toolCalls={c.tool_calls} sync={syncFor(c, 'tool:T1')} />);
    await user.click(screen.getByRole('button', { name: 'Thread' }));
    expect(screen.queryByTestId('trace-tab-no-sync')).toBeNull();
    expect(screen.getByRole('button', { name: 'Select tool call read_file, ok' })).toHaveAttribute('aria-current', 'true');
  });
});

describe('Events ↔ Trace in the run inspector', () => {
  it('"Show in trace" keeps the selected key and opens the Trace view', async () => {
    const user = userEvent.setup();
    const onShowInTrace = vi.fn();
    render(<EventInspector capsule={makeCapsule()} selectedKey="tool:T1" onSelectKey={() => {}} onShowInTrace={onShowInTrace} />);
    await user.click(screen.getByRole('button', { name: 'Show in trace (Waterfall)' }));
    expect(onShowInTrace).toHaveBeenCalledWith('tool:T1');
  });

  it('focuses the list and scrolls the selected event into view when opened from the trace', () => {
    const onFocused = vi.fn();
    render(<EventInspector capsule={makeCapsule()} selectedKey="tool:T2" onSelectKey={() => {}} focusOnMount onFocused={onFocused} />);
    const list = screen.getByRole('listbox');
    expect(document.activeElement).toBe(list);
    expect(onFocused).toHaveBeenCalledTimes(1);
    const option = screen.getByRole('option', { selected: true });
    expect(scrollSpy).toHaveBeenCalled();
    expect(scrollSpy.mock.contexts.at(-1)).toBe(option);
  });

  it('takes no focus and does not scroll on a plain load', () => {
    const before = document.activeElement;
    render(<EventInspector capsule={makeCapsule()} selectedKey="tool:T2" onSelectKey={() => {}} />);
    expect(document.activeElement).toBe(before);
    expect(scrollSpy).not.toHaveBeenCalled();
  });

  it('says a transport attempt is not in the trace instead of offering the link', () => {
    render(<EventInspector capsule={makeCapsule()} selectedKey="transport:W1" onSelectKey={() => {}} onShowInTrace={() => {}} />);
    expect(screen.queryByRole('button', { name: 'Show in trace (Waterfall)' })).toBeNull();
    expect(screen.getByText(NOT_DRAWN_TRANSPORT)).toBeInTheDocument();
  });

  it('wires both directions through ?event= and the view switch', async () => {
    const user = userEvent.setup();
    const onSelectEvent = vi.fn();
    const setDetailView = vi.fn();
    const props = {
      selected: run, capsule: makeCapsule(), detailError: null, runs: [run], isDistributed: false,
      setDetailView, replayResult: null, secretsState: null, childrenState: null, forensicsState: null,
      onSelect: () => {}, onAction: () => {}, selectedEventKey: 'tool:T1', onSelectEvent,
    };
    const { rerender } = render(<RunInspector {...props} detailView="events" />);
    await user.click(screen.getByRole('button', { name: 'Show in trace (Waterfall)' }));
    expect(onSelectEvent).toHaveBeenLastCalledWith('tool:T1');
    expect(setDetailView).toHaveBeenLastCalledWith('trace');

    rerender(<RunInspector {...props} detailView="trace" />);
    const selectedCall = screen.getByRole('button', { name: /tool call read_file, ok/ });
    expect(selectedCall).toHaveAttribute('aria-current', 'true');
    // Arrived from "Show in trace": focus is on the selected call, not <body>.
    expect(document.activeElement).toBe(selectedCall);
    await user.click(screen.getByRole('button', { name: /tool call send_email, failed/ }));
    expect(onSelectEvent).toHaveBeenLastCalledWith('tool:T2');
    await user.click(screen.getByRole('button', { name: 'Open in Events' }));
    expect(onSelectEvent).toHaveBeenLastCalledWith('tool:T1');
    expect(setDetailView).toHaveBeenLastCalledWith('events');

    rerender(<RunInspector {...props} detailView="events" />);
    // Arrived from "Open in Events": the event list has focus.
    expect(document.activeElement).toBe(screen.getByRole('listbox'));
  });

  it('takes no focus when a view is opened by a plain URL load', () => {
    const props = {
      selected: run, capsule: makeCapsule(), detailError: null, runs: [run], isDistributed: false,
      setDetailView: vi.fn(), replayResult: null, secretsState: null, childrenState: null, forensicsState: null,
      onSelect: () => {}, onAction: () => {}, selectedEventKey: 'tool:T1', onSelectEvent: vi.fn(),
    };
    const before = document.activeElement;
    const { rerender } = render(<RunInspector {...props} detailView="trace" />);
    expect(document.activeElement).toBe(before);
    rerender(<RunInspector {...props} detailView="events" />);
    expect(document.activeElement).toBe(before);
  });
});
