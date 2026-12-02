/**
 * Issue #268, third slice — the Trace view's Thread and Swimlane tabs follow
 * the shared `?event=` selection, and "Jump to first failure" selects the
 * run's first observed failure in every view.
 *
 * Acceptance criteria pinned here:
 * - Thread and Swimlane match a call to its event by record identity, mark the
 *   selected one (`aria-current`), scroll it into view and say it once,
 *   politely; choosing a call (mouse or keyboard) selects its exact key.
 * - A selection they cannot draw (an HTTP attempt, a key not in the capsule)
 *   is said once, not replaced by another call; a capsule without a root span
 *   still draws its calls there.
 * - "Jump to first failure" selects the earliest event whose recorded status is
 *   not `success` (a failed HTTP attempt inside an SDK call is skipped), moves
 *   focus to it in the open tab and announces nothing twice.
 * - With no failed call the control says "No recorded model or tool call
 *   failed." (scoped to calls: the run itself may still have failed) and names
 *   what it did not count (attempts, events without a status).
 * - The Swimlane chart is one Tab stop (roving tabindex); arrow keys, Home and
 *   End move between bars, Enter/Space selects. Bar labels use `--color-bg` on
 *   opaque status fills (contrast measured in AgentSwimlane.tsx).
 */
import { useState } from 'react';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { FullCapsule, RunSummary } from '@/lib/api';
import type { TraceSync } from '@/components/capsule/TraceWaterfall';
import TraceView from '@/components/capsule/TraceView';
import ConversationThread from '@/components/capsule/ConversationThread';
import AgentSwimlane from '@/components/capsule/AgentSwimlane';
import { callRowId } from '@/components/capsule/callSelection';
import RunInspector from '@/components/dashboard/tabs/runs/RunInspector';
import EventInspector from '@/components/dashboard/tabs/runs/EventInspector';
import {
  NOT_DRAWN_NO_ROOT, NOT_DRAWN_TRANSPORT, NO_FAILED_EVENTS, callViewsNotDrawn, firstFailureTarget, traceSelection,
} from '@/components/dashboard/tabs/runs/traceSync';

const T = (ms: number) => new Date(Date.UTC(2026, 11, 2, 10, 0, 0) + ms).toISOString();

const ROOT_SPAN = { span_id: 'S0', name: 'nova.capture', duration_ms: 3000, started_at: T(0) };

function makeCapsule(over: Record<string, unknown> = {}): FullCapsule {
  return {
    run_id: 'R1', capsule_path: '/c/R1',
    manifest: { run_id: 'R1', tool_call_count: 2 },
    trace: [ROOT_SPAN], lineage: [], assets: [], inputs: [], outputs: [],
    model_calls: [
      { model_call_id: 'M1', started_at: T(0), duration_ms: 50, status: 'success', 'gen_ai.request.model': 'gpt-x' },
    ],
    transport_model_calls: [
      { model_call_id: 'W1', started_at: T(10), status: 'error', endpoint: 'https://api.example/v1',
        extensions: { 'io.novafabric.record_role': 'transport', 'io.novafabric.logical_call_id': 'M1' } },
    ],
    tool_calls: [
      { tool_call_id: 'T1', started_at: T(1000), duration_ms: 20, status: 'success', tool_name: 'read_file' },
      { tool_call_id: 'T2', started_at: T(2000), duration_ms: 30, status: 'timeout', tool_name: 'send_email' },
      { tool_call_id: 'T3', started_at: T(2500), duration_ms: 30, status: 'error', tool_name: 'later_fail' },
    ],
    ...over,
  } as unknown as FullCapsule;
}

function syncFor(capsule: FullCapsule, key: string, over: Partial<TraceSync> = {}): TraceSync {
  const sel = traceSelection(capsule, key);
  return {
    rows: sel.rows,
    selectedKey: key,
    selectedParentSpanId: sel.selectedParentSpanId,
    notDrawn: callViewsNotDrawn(sel),
    onSelect: vi.fn(),
    onOpenDetail: vi.fn(),
    ...over,
  };
}

/** The live regions whose text mentions `needle`. */
function liveWith(needle: string): Element[] {
  return [...document.querySelectorAll('[aria-live],[role="status"],[role="alert"]')]
    .filter(el => (el.textContent ?? '').includes(needle));
}

/** TraceView with a real shared selection, the way RunInspector wires it. */
function Harness({ capsule, initialKey = '', onSelect }: {
  capsule: FullCapsule; initialKey?: string; onSelect?: (k: string) => void;
}) {
  const [key, setKey] = useState(initialKey);
  const sel = traceSelection(capsule, key);
  return (
    <TraceView
      trace={capsule.trace}
      modelCalls={capsule.model_calls}
      toolCalls={capsule.tool_calls}
      sync={{
        rows: sel.rows,
        selectedKey: key,
        selectedParentSpanId: sel.selectedParentSpanId,
        notDrawn: sel.notDrawn,
        notDrawnInCalls: callViewsNotDrawn(sel),
        onSelect: k => { onSelect?.(k); setKey(k); },
        onOpenDetail: () => {},
        firstFailure: firstFailureTarget(capsule),
      }}
    />
  );
}

const run: RunSummary = {
  run_id: 'R1', status: 'failure', created_at: T(0), finished_at: T(3000), duration_ms: 3000,
  exit_code: 1, model_call_count: 1, tool_call_count: 3, mutating_tool_count: 0,
  command: ['python', 'agent.py'], novafabric_version: '0.110.0', capsule_path: '/c/R1',
};

const originalScroll = Element.prototype.scrollIntoView;
let scrollSpy: ReturnType<typeof vi.fn>;
beforeEach(() => {
  scrollSpy = vi.fn();
  Element.prototype.scrollIntoView = scrollSpy as unknown as Element['scrollIntoView'];
});
afterEach(() => {
  Element.prototype.scrollIntoView = originalScroll;
});

describe('first failure target', () => {
  it('is the earliest event whose recorded status is not success, skipping an attempt inside an SDK call', () => {
    expect(firstFailureTarget(makeCapsule())).toEqual({ kind: 'found', key: 'tool:T2', label: 'tool call send_email' });
  });

  it('says there is none, and names the failed attempts and status-less events it did not count', () => {
    const c = makeCapsule({
      tool_calls: [
        { tool_call_id: 'T1', started_at: T(1000), status: 'success', tool_name: 'read_file' },
        { tool_call_id: 'U', started_at: T(1200), tool_name: 'no_status' },
      ],
    });
    const t = firstFailureTarget(c);
    expect(t.kind).toBe('none');
    if (t.kind !== 'none') return;
    expect(t.message.startsWith(NO_FAILED_EVENTS)).toBe(true);
    expect(t.message).toContain('1 HTTP attempt inside an SDK call failed');
    expect(t.message).toContain('1 event has no recorded status.');
  });

  it('says "No recorded model or tool call failed." alone when every call succeeded', () => {
    const c = makeCapsule({ transport_model_calls: [], tool_calls: [] });
    expect(firstFailureTarget(c)).toEqual({ kind: 'none', message: NO_FAILED_EVENTS });
  });

  it('does not claim "no failures" when nothing could be checked', () => {
    const none = firstFailureTarget(makeCapsule({ model_calls: [], transport_model_calls: [], tool_calls: [] }));
    expect(none.kind === 'none' && none.message).toMatch(/No model or tool calls are recorded/);
    const missing = firstFailureTarget(makeCapsule({
      capsule_available: false, model_calls: [], transport_model_calls: [], tool_calls: [],
    }));
    expect(missing.kind === 'none' && missing.message).toMatch(/not on disk/);
  });

  it('lets the call tabs draw calls without a root span, but not an HTTP attempt', () => {
    const noRoot = makeCapsule({ trace: [] });
    expect(traceSelection(noRoot, 'tool:T1').notDrawn).toBe(NOT_DRAWN_NO_ROOT);
    expect(callViewsNotDrawn(traceSelection(noRoot, 'tool:T1'))).toBeNull();
    expect(callViewsNotDrawn(traceSelection(makeCapsule(), 'transport:W1'))).toBe(NOT_DRAWN_TRANSPORT);
    expect(callViewsNotDrawn(traceSelection(makeCapsule(), 'tool:NOPE'))).toContain('not in this run');
  });
});

describe('Thread follows the shared selection', () => {
  it('marks, scrolls to and announces the selected call once, without moving focus', () => {
    const c = makeCapsule();
    const before = document.activeElement;
    render(<ConversationThread modelCalls={c.model_calls} toolCalls={c.tool_calls} sync={syncFor(c, 'tool:T2')} />);
    const row = document.getElementById(callRowId('Thread', 'tool:T2'));
    expect(row).toHaveAttribute('data-selected', 'true');
    // One name whether selected or not: aria-current says which one is.
    expect(screen.getByRole('button', { name: 'Select tool call send_email, failed' })).toHaveAttribute('aria-current', 'true');
    expect(screen.getByRole('button', { name: 'Select tool call read_file, ok' })).not.toHaveAttribute('aria-current');
    expect(document.querySelectorAll('[data-selected="true"]')).toHaveLength(1);
    expect(scrollSpy).toHaveBeenCalledTimes(1);
    expect(scrollSpy.mock.contexts[0]).toBe(row);
    expect(liveWith('send_email')).toHaveLength(1);
    expect(liveWith('send_email')[0]).toHaveTextContent('Thread: tool call send_email selected.');
    expect(liveWith('send_email')[0]).toHaveAttribute('aria-live', 'polite');
    expect(document.activeElement).toBe(before);
  });

  it('selects the chosen call by its exact key and opens the selected one in Events', async () => {
    const user = userEvent.setup();
    const c = makeCapsule();
    const sync = syncFor(c, 'tool:T2');
    render(<ConversationThread modelCalls={c.model_calls} toolCalls={c.tool_calls} sync={sync} />);
    await user.click(screen.getByRole('button', { name: 'Select model call gpt-x, ok' }));
    expect(sync.onSelect).toHaveBeenCalledWith('model:M1');
    await user.click(screen.getByRole('button', { name: 'Open in Events' }));
    expect(sync.onOpenDetail).toHaveBeenCalledWith('tool:T2');
  });

  it('is keyboard selectable: Enter on a call\'s Select button selects it', async () => {
    const user = userEvent.setup();
    const c = makeCapsule();
    const sync = syncFor(c, '');
    render(<ConversationThread modelCalls={c.model_calls} toolCalls={c.tool_calls} sync={sync} />);
    screen.getByRole('button', { name: 'Select tool call read_file, ok' }).focus();
    await user.keyboard('{Enter}');
    expect(sync.onSelect).toHaveBeenCalledWith('tool:T1');
  });

  it('says once why a selected HTTP attempt is not drawn and marks no call', () => {
    const c = makeCapsule();
    render(<ConversationThread modelCalls={c.model_calls} toolCalls={c.tool_calls} sync={syncFor(c, 'transport:W1')} />);
    const note = screen.getByTestId('thread-not-drawn');
    expect(note).toHaveTextContent(NOT_DRAWN_TRANSPORT);
    expect(note.closest('[aria-live],[role="status"],[role="alert"]')).toBeNull();
    expect(liveWith(NOT_DRAWN_TRANSPORT)).toHaveLength(1);
    expect(document.querySelectorAll('[data-selected="true"]')).toHaveLength(0);
  });

  it('stays read-only without a sync prop', () => {
    const c = makeCapsule();
    render(<ConversationThread modelCalls={c.model_calls} toolCalls={c.tool_calls} />);
    expect(screen.queryByRole('button', { name: /^Select/ })).toBeNull();
    expect(screen.queryByTestId('thread-sync-help')).toBeNull();
  });
});

describe('Swimlane follows the shared selection', () => {
  it('marks, scrolls to and announces the selected bar once, without moving focus', () => {
    const c = makeCapsule();
    const before = document.activeElement;
    render(<AgentSwimlane modelCalls={c.model_calls} toolCalls={c.tool_calls} sync={syncFor(c, 'tool:T2')} />);
    const bar = screen.getByRole('button', { name: 'tool call send_email, failed' });
    expect(bar).toHaveAttribute('aria-current', 'true');
    expect(bar.id).toBe(callRowId('Swimlane', 'tool:T2'));
    expect(document.querySelectorAll('[aria-current="true"]')).toHaveLength(1);
    expect(scrollSpy).toHaveBeenCalledTimes(1);
    expect(scrollSpy.mock.contexts[0]).toBe(bar);
    expect(liveWith('send_email')).toHaveLength(1);
    expect(liveWith('send_email')[0]).toHaveTextContent('Swimlane: tool call send_email selected.');
    expect(document.activeElement).toBe(before);
  });

  it('is one Tab stop: arrow keys, Home and End move between bars, Enter or Space selects', async () => {
    const user = userEvent.setup();
    const c = makeCapsule();
    const sync = syncFor(c, '');
    render(<AgentSwimlane modelCalls={c.model_calls} toolCalls={c.tool_calls} sync={sync} />);
    const bars = screen.getAllByRole('button');
    expect(bars.filter(b => b.tabIndex === 0)).toHaveLength(1);
    await user.tab();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'model call gpt-x, ok' }));
    await user.keyboard('{ArrowRight}');
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'tool call read_file, ok' }));
    expect(sync.onSelect).not.toHaveBeenCalled();
    await user.keyboard('{Enter}');
    expect(sync.onSelect).toHaveBeenLastCalledWith('tool:T1');
    await user.keyboard('{End}');
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'tool call later_fail, failed' }));
    await user.keyboard(' ');
    expect(sync.onSelect).toHaveBeenLastCalledWith('tool:T3');
    await user.keyboard('{Home}');
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'model call gpt-x, ok' }));
    await user.keyboard('{ArrowLeft}');
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'model call gpt-x, ok' }));
    // Still one Tab stop: Tab leaves the chart instead of walking every bar.
    expect(screen.getAllByRole('button').filter(b => b.tabIndex === 0)).toHaveLength(1);
    await user.tab();
    expect(screen.getAllByRole('button')).not.toContain(document.activeElement);
  });

  it('puts the Tab stop on the selected bar', () => {
    const c = makeCapsule();
    render(<AgentSwimlane modelCalls={c.model_calls} toolCalls={c.tool_calls} sync={syncFor(c, 'tool:T2')} />);
    const tabbable = screen.getAllByRole('button').filter(b => b.tabIndex === 0);
    expect(tabbable).toEqual([screen.getByRole('button', { name: 'tool call send_email, failed' })]);
  });

  it('draws opaque bars whose label uses the theme background colour (contrast-checked fills)', () => {
    const c = makeCapsule();
    render(<AgentSwimlane modelCalls={c.model_calls} toolCalls={c.tool_calls} sync={syncFor(c, '')} />);
    for (const bar of screen.getAllByRole('button')) {
      expect(bar.className).not.toMatch(/opacity-/);
      expect(bar.querySelector('span')!.className).toContain('text-[var(--color-bg)]');
      expect(bar.querySelector('span')!.className).not.toContain('text-white');
    }
  });

  it('says a linked event not in this capsule is not drawn', () => {
    const c = makeCapsule();
    render(<AgentSwimlane modelCalls={c.model_calls} toolCalls={c.tool_calls} sync={syncFor(c, 'tool:NOPE')} />);
    expect(screen.getByTestId('swimlane-not-drawn')).toHaveTextContent('not in this run');
    expect(document.querySelectorAll('[aria-current="true"]')).toHaveLength(0);
  });

  it('stays read-only without a sync prop', () => {
    const c = makeCapsule();
    render(<AgentSwimlane modelCalls={c.model_calls} toolCalls={c.tool_calls} />);
    expect(screen.queryByRole('button')).toBeNull();
  });
});

describe('Jump to first failure', () => {
  it('selects the first failure in the Thread tab and moves focus to it, announcing nothing twice', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    render(<Harness capsule={makeCapsule()} initialKey="tool:T1" onSelect={onSelect} />);
    await user.click(screen.getByRole('button', { name: 'Thread' }));
    expect(liveWith('read_file')).toHaveLength(1);
    await user.click(screen.getByRole('button', { name: 'Jump to first failure' }));
    expect(onSelect).toHaveBeenCalledWith('tool:T2');
    const selected = screen.getByRole('button', { name: 'Select tool call send_email, failed' });
    expect(document.activeElement).toBe(selected);
    // The focused button speaks the selection: no live region repeats it.
    expect(liveWith('send_email')).toHaveLength(0);
    expect(scrollSpy.mock.contexts.at(-1)).toBe(document.getElementById(callRowId('Thread', 'tool:T2')));
  });

  it('selects the first failure in the Swimlane tab and moves focus to its bar', async () => {
    const user = userEvent.setup();
    render(<Harness capsule={makeCapsule()} />);
    await user.click(screen.getByRole('button', { name: 'Swimlane' }));
    await user.click(screen.getByRole('button', { name: 'Jump to first failure' }));
    const bar = screen.getByRole('button', { name: 'tool call send_email, failed' });
    expect(bar).toHaveAttribute('aria-current', 'true');
    expect(document.activeElement).toBe(bar);
    expect(liveWith('send_email')).toHaveLength(0);
  });

  it('selects the first failure in the Waterfall too', async () => {
    const user = userEvent.setup();
    render(<Harness capsule={makeCapsule()} />);
    await user.click(screen.getByRole('button', { name: 'Jump to first failure' }));
    const call = screen.getByRole('button', { name: /tool call send_email, failed/ });
    expect(call).toHaveAttribute('aria-current', 'true');
    expect(document.activeElement).toBe(call);
    expect(liveWith('send_email')).toHaveLength(0);
  });

  it('goes back to the first failure when it is already selected', async () => {
    const user = userEvent.setup();
    render(<Harness capsule={makeCapsule()} initialKey="tool:T2" />);
    await user.click(screen.getByRole('button', { name: 'Thread' }));
    await user.click(screen.getByRole('button', { name: 'Jump to first failure' }));
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Select tool call send_email, failed' }));
  });

  it('a later click selects normally again (one announcement, focus stays on the clicked call)', async () => {
    const user = userEvent.setup();
    render(<Harness capsule={makeCapsule()} />);
    await user.click(screen.getByRole('button', { name: 'Thread' }));
    await user.click(screen.getByRole('button', { name: 'Jump to first failure' }));
    const other = screen.getByRole('button', { name: 'Select tool call later_fail, failed' });
    await user.click(other);
    expect(liveWith('later_fail')).toHaveLength(1);
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Select tool call later_fail, failed' }));
  });

  it('says "No recorded model or tool call failed." instead of a control when no call failed', () => {
    const c = makeCapsule({ transport_model_calls: [], tool_calls: [] });
    render(<Harness capsule={c} />);
    expect(screen.queryByRole('button', { name: 'Jump to first failure' })).toBeNull();
    expect(screen.getByTestId('trace-no-failure')).toHaveTextContent(NO_FAILED_EVENTS);
  });

  it('is offered by the run inspector\'s Trace view and selects through ?event=', async () => {
    const user = userEvent.setup();
    const onSelectEvent = vi.fn();
    render(
      <RunInspector
        selected={run} capsule={makeCapsule()} detailError={null} runs={[run]} isDistributed={false}
        detailView="trace" setDetailView={() => {}} replayResult={null} secretsState={null}
        childrenState={null} forensicsState={null} onSelect={() => {}} onAction={() => {}}
        selectedEventKey="" onSelectEvent={onSelectEvent}
      />,
    );
    const control = screen.getByTestId('trace-first-failure');
    await user.click(within(control).getByRole('button', { name: 'Jump to first failure' }));
    expect(onSelectEvent).toHaveBeenCalledWith('tool:T2');
  });

  it('does not say the run had no failures under a failed-run banner whose calls all succeeded', () => {
    const c = makeCapsule({ transport_model_calls: [], tool_calls: [] });
    render(
      <RunInspector
        selected={run} capsule={c} detailError={null} runs={[run]} isDistributed={false}
        detailView="trace" setDetailView={() => {}} replayResult={null} secretsState={null}
        childrenState={null} forensicsState={null} onSelect={() => {}} onAction={() => {}}
        selectedEventKey="" onSelectEvent={() => {}}
      />,
    );
    expect(screen.getByTestId('run-failure-banner')).toBeInTheDocument();
    const note = screen.getByTestId('trace-no-failure');
    expect(note).toHaveTextContent('No recorded model or tool call failed.');
    expect(note.textContent).not.toMatch(/in this run/);
  });

  it('the Events view says the same thing when nothing failed', () => {
    const c = makeCapsule({ transport_model_calls: [], tool_calls: [] });
    render(<EventInspector capsule={c} selectedKey="" onSelectKey={() => {}} />);
    expect(screen.queryByRole('button', { name: 'Jump to first failure' })).toBeNull();
    expect(screen.getByTestId('event-no-failure')).toHaveTextContent(NO_FAILED_EVENTS);
  });
});
