/**
 * Run explorer Events view — keyboard steps while "Failed events only" hides
 * the selected event.
 *
 * Acceptance criteria pinned here:
 * - The filter never changes the selection by itself.
 * - ↓/j go to the first listed event after the selection in recorded order,
 *   ↑/k to the last one before it, so a step never jumps back to the start.
 * - With no listed event in that direction the selection stays (no wrap-around).
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { FullCapsule } from '@/lib/api';
import EventInspector from '@/components/dashboard/tabs/runs/EventInspector';

const T = (ms: number) => new Date(Date.UTC(2026, 10, 27, 10, 0, 0) + ms).toISOString();

/** Eight tool calls in recorded order; T1, T3 and T5 failed. */
const capsule = (() => {
  const failed = new Set([1, 3, 5]);
  const tool_calls = Array.from({ length: 8 }, (_, i) => ({
    tool_call_id: `T${i}`, started_at: T(i * 10), tool_name: `tool_${i}`,
    status: failed.has(i) ? 'error' : 'success',
  }));
  return {
    run_id: 'R-filter', capsule_path: '/c/R-filter',
    manifest: { run_id: 'R-filter', tool_call_count: tool_calls.length },
    trace: [], lineage: [], assets: [], inputs: [], outputs: [],
    model_calls: [], transport_model_calls: [], tool_calls,
  } as unknown as FullCapsule;
})();

const listbox = () => screen.getByRole('listbox', { name: 'Run events in recorded order' });
const key = (i: number) => `tool:T${i}`;

/** Open on event `i`, then switch the list to failed events only. */
function openFiltered(i: number) {
  const onSelectKey = vi.fn();
  render(<EventInspector capsule={capsule} selectedKey={key(i)} onSelectKey={onSelectKey} />);
  fireEvent.click(screen.getByRole('checkbox', { name: 'Failed events only' }));
  return onSelectKey;
}

describe('EventInspector keys with the selection filtered out', () => {
  it('keeps the selection when the filter is switched on', () => {
    const onSelectKey = openFiltered(4);
    expect(onSelectKey).not.toHaveBeenCalled();
    expect(listbox()).not.toHaveAttribute('aria-activedescendant');
  });

  it.each([['j'], ['ArrowDown']])('%s goes to the next failed event after the selection', (press) => {
    const onSelectKey = openFiltered(4);
    fireEvent.keyDown(listbox(), { key: press });
    expect(onSelectKey).toHaveBeenCalledWith(key(5), 'browse');
  });

  it.each([['k'], ['ArrowUp']])('%s goes to the failed event before the selection', (press) => {
    const onSelectKey = openFiltered(4);
    fireEvent.keyDown(listbox(), { key: press });
    expect(onSelectKey).toHaveBeenCalledWith(key(3), 'browse');
  });

  it('stays when no failed event follows', () => {
    const onSelectKey = openFiltered(7);
    fireEvent.keyDown(listbox(), { key: 'j' });
    expect(onSelectKey).not.toHaveBeenCalled();
  });

  it('stays when no failed event comes before', () => {
    const onSelectKey = openFiltered(0);
    fireEvent.keyDown(listbox(), { key: 'k' });
    expect(onSelectKey).not.toHaveBeenCalled();
  });

  it('keeps Home and End on the ends of the listed events', () => {
    const onSelectKey = openFiltered(4);
    fireEvent.keyDown(listbox(), { key: 'End' });
    expect(onSelectKey).toHaveBeenLastCalledWith(key(5), 'browse');
    fireEvent.keyDown(listbox(), { key: 'Home' });
    expect(onSelectKey).toHaveBeenLastCalledWith(key(1), 'browse');
  });
});
