/**
 * Run explorer Events view — the list mounts a bounded window of rows.
 *
 * Acceptance criteria pinned here:
 * - However long the run, at most `EVENT_WINDOW_MAX` option rows are mounted,
 *   and "Show more" stops adding rows at the top once the window is full.
 * - "Show earlier" brings back rows dropped from the top.
 * - A run longer than the window says so and names where every record is
 *   (`model-calls.jsonl`, `tool-calls.jsonl`); a short run says nothing.
 * - Keyboard: End/Home move the window with the selection, the selected row is
 *   always mounted after a key press, its `aria-posinset` is its position in the
 *   whole list, and `aria-activedescendant` never points at an unmounted row.
 * - A linked event past the first page is still shown.
 * - When "Show more" / "Show earlier" reaches the end of the list and
 *   disappears, keyboard focus moves to the list, not to the page.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { FullCapsule } from '@/lib/api';
import EventInspector, { EVENT_PAGE, EVENT_WINDOW_MAX } from '@/components/dashboard/tabs/runs/EventInspector';
import { clampWindow, showEarlier, showLater, windowIncluding } from '@/components/dashboard/tabs/runs/eventWindow';

const T = (ms: number) => new Date(Date.UTC(2026, 10, 27, 10, 0, 0) + ms).toISOString();

function longRun(n: number): FullCapsule {
  const tool_calls = Array.from({ length: n }, (_, i) => ({
    tool_call_id: `T${i}`, started_at: T(i * 10), status: 'success', tool_name: `tool_${i}`,
  }));
  return {
    run_id: 'R-long', capsule_path: '/c/R-long',
    manifest: { run_id: 'R-long', tool_call_count: n },
    trace: [], lineage: [], assets: [], inputs: [], outputs: [],
    model_calls: [], transport_model_calls: [], tool_calls,
  } as unknown as FullCapsule;
}

// Role queries compute accessible names over every element; with up to 1,000
// rows mounted they are too slow for a unit test, so these use selectors.
const options = () => Array.from(document.querySelectorAll<HTMLElement>('[role="option"]'));
const selectedOption = () => options().find(o => o.getAttribute('aria-selected') === 'true');
const listbox = () => document.querySelector<HTMLElement>('[role="listbox"][aria-label="Run events in recorded order"]')!;
/** The paging button whose text matches, or null. */
const pager = (text: RegExp | string) =>
  Array.from(document.querySelectorAll('button')).find(b =>
    typeof text === 'string' ? b.textContent?.trim() === text : text.test(b.textContent?.trim() ?? '')) ?? null;

describe('eventWindow helpers', () => {
  it('clamps to the list and to the maximum', () => {
    expect(clampWindow({ start: 0, end: 200 }, 450, 1000)).toEqual({ start: 0, end: 200 });
    expect(clampWindow({ start: 0, end: 5000 }, 50_000, 1000)).toEqual({ start: 4000, end: 5000 });
    expect(clampWindow({ start: 300, end: 500 }, 100, 1000)).toEqual({ start: 100, end: 100 });
  });

  it('moves the window as little as needed to include a row', () => {
    expect(windowIncluding({ start: 0, end: 200 }, 300, 450, 1000)).toEqual({ start: 0, end: 301 });
    expect(windowIncluding({ start: 0, end: 200 }, 49_999, 50_000, 1000)).toEqual({ start: 49_000, end: 50_000 });
    expect(windowIncluding({ start: 49_000, end: 50_000 }, 0, 50_000, 1000)).toEqual({ start: 0, end: 1000 });
    expect(windowIncluding({ start: 49_000, end: 50_000 }, 48_999, 50_000, 1000)).toEqual({ start: 48_999, end: 49_999 });
    expect(windowIncluding({ start: 0, end: 200 }, -1, 450, 1000)).toEqual({ start: 0, end: 200 });
  });

  it('pages later and earlier without exceeding the maximum', () => {
    expect(showLater({ start: 0, end: 200 }, 450, 200, 1000)).toEqual({ start: 0, end: 400 });
    expect(showLater({ start: 0, end: 400 }, 450, 200, 1000)).toEqual({ start: 0, end: 450 });
    expect(showLater({ start: 0, end: 1000 }, 5000, 200, 1000)).toEqual({ start: 200, end: 1200 });
    expect(showEarlier({ start: 200, end: 1200 }, 5000, 200, 1000)).toEqual({ start: 0, end: 1000 });
    expect(showEarlier({ start: 100, end: 300 }, 5000, 200, 1000)).toEqual({ start: 0, end: 300 });
  });
});

// Each test mounts up to 1,000 rows several times (about 4 s locally for the
// longest), so the default 5 s timeout leaves too little headroom on CI.
describe('EventInspector window', { timeout: 30_000 }, () => {
  it('never mounts more than EVENT_WINDOW_MAX rows and says where the rest are', () => {
    const total = EVENT_WINDOW_MAX + 3 * EVENT_PAGE;
    render(<EventInspector capsule={longRun(total)} />);
    expect(options()).toHaveLength(EVENT_PAGE);
    const cap = screen.getByTestId('event-window-cap');
    expect(cap).toHaveTextContent(`at most ${EVENT_WINDOW_MAX.toLocaleString()} events at a time`);
    expect(cap).toHaveTextContent('model-calls.jsonl');
    expect(cap).toHaveTextContent('tool-calls.jsonl');

    // Page until the end: the window fills, then slides.
    for (let i = 0; i < total / EVENT_PAGE + 2; i++) {
      const more = pager(/^Show \d+ more$/);
      if (!more) break;
      fireEvent.click(more);
      expect(options().length).toBeLessThanOrEqual(EVENT_WINDOW_MAX);
    }
    expect(options()).toHaveLength(EVENT_WINDOW_MAX);
    expect(pager(/^Show \d+ more$/)).toBeNull();
    expect(screen.getByTestId('event-window')).toHaveTextContent(
      `Showing events ${(total - EVENT_WINDOW_MAX + 1).toLocaleString()}–${total.toLocaleString()} of ${total.toLocaleString()}`,
    );
    expect(screen.getByTestId('event-window-above')).toHaveTextContent(
      `${(total - EVENT_WINDOW_MAX).toLocaleString()} earlier events not shown`,
    );
    expect(options()[0]).toHaveAttribute('aria-posinset', String(total - EVENT_WINDOW_MAX + 1));
    expect(options()[0]).toHaveAttribute('aria-setsize', String(total));

    fireEvent.click(pager(`Show ${EVENT_PAGE} earlier`)!);
    expect(options()).toHaveLength(EVENT_WINDOW_MAX);
    expect(options()[0]).toHaveAttribute('aria-posinset', String(total - EVENT_WINDOW_MAX - EVENT_PAGE + 1));
  });

  it('moves the window with End and Home, keeping the selected row mounted', () => {
    const total = EVENT_WINDOW_MAX * 3;
    render(<EventInspector capsule={longRun(total)} />);
    const list = listbox();
    list.focus();

    fireEvent.keyDown(list, { key: 'End' });
    expect(options().length).toBeLessThanOrEqual(EVENT_WINDOW_MAX);
    expect(selectedOption()).toHaveTextContent(`tool_${total - 1}`);
    expect(selectedOption()).toHaveAttribute('aria-posinset', String(total));
    expect(list).toHaveAttribute('aria-activedescendant', selectedOption()!.id);

    fireEvent.keyDown(list, { key: 'ArrowUp' });
    expect(selectedOption()).toHaveTextContent(`tool_${total - 2}`);
    // The window did not jump: the last row is still mounted.
    expect(options().at(-1)).toHaveTextContent(`tool_${total - 1}`);

    fireEvent.keyDown(list, { key: 'Home' });
    expect(options().length).toBeLessThanOrEqual(EVENT_WINDOW_MAX);
    expect(selectedOption()).toHaveTextContent('tool_0');
    expect(options()[0]).toHaveAttribute('aria-posinset', '1');
    expect(list).toHaveAttribute('aria-activedescendant', selectedOption()!.id);
  });

  it('drops aria-activedescendant when paging moves the selection out, and a key brings it back', () => {
    const total = EVENT_WINDOW_MAX * 2;
    render(<EventInspector capsule={longRun(total)} />);
    const list = listbox();
    expect(selectedOption()).toHaveTextContent('tool_0');
    for (let i = 0; i < EVENT_WINDOW_MAX / EVENT_PAGE + 1; i++) {
      fireEvent.click(pager(/^Show \d+ more$/)!);
    }
    // tool_0 has slid out of the window: nothing is selected among mounted rows.
    expect(selectedOption()).toBeUndefined();
    expect(list).not.toHaveAttribute('aria-activedescendant');

    list.focus();
    fireEvent.keyDown(list, { key: 'ArrowDown' });
    expect(selectedOption()).toHaveTextContent('tool_1');
    expect(list).toHaveAttribute('aria-activedescendant', selectedOption()!.id);
  });

  it('moves focus to the list when the paging button it used disappears', () => {
    const total = EVENT_PAGE * 2 + 5;
    render(<EventInspector capsule={longRun(total)} />);
    const list = listbox();

    const more = pager(`Show ${EVENT_PAGE} more`)!;
    more.focus();
    fireEvent.click(more);
    // Still more to show: the button stays and keeps focus.
    expect(document.activeElement).toBe(pager('Show 5 more')!);

    const last = pager('Show 5 more')!;
    last.focus();
    fireEvent.click(last);
    expect(pager(/^Show \d+ more$/)).toBeNull();
    expect(document.activeElement).toBe(list);
  });

  it('moves focus to the list when "Show earlier" reaches the top', () => {
    const total = EVENT_WINDOW_MAX + EVENT_PAGE;
    render(<EventInspector capsule={longRun(total)} />);
    const list = listbox();
    list.focus();
    fireEvent.keyDown(list, { key: 'End' });
    const earlier = pager(`Show ${EVENT_PAGE} earlier`)!;
    earlier.focus();
    fireEvent.click(earlier);
    expect(pager(/^Show \d+ earlier$/)).toBeNull();
    expect(document.activeElement).toBe(list);
  });

  it('shows a linked event far down the list inside a bounded window', () => {
    const total = EVENT_WINDOW_MAX * 4;
    const target = EVENT_WINDOW_MAX * 3 + 7;
    render(<EventInspector capsule={longRun(total)} selectedKey={`tool:T${target}`} onSelectKey={() => {}} />);
    expect(options().length).toBeLessThanOrEqual(EVENT_WINDOW_MAX);
    expect(selectedOption()).toHaveTextContent(`tool_${target}`);
    expect(selectedOption()).toHaveAttribute('aria-posinset', String(target + 1));
  });

  it('says nothing about a cap when the run fits in the window', () => {
    render(<EventInspector capsule={longRun(EVENT_PAGE + 5)} />);
    expect(screen.queryByTestId('event-window-cap')).toBeNull();
    expect(screen.queryByTestId('event-window-above')).toBeNull();
    expect(screen.getByTestId('event-window')).toHaveTextContent(`Showing ${EVENT_PAGE} of ${EVENT_PAGE + 5} events`);
  });
});
