/**
 * Where keyboard focus goes when the open run or event changes other than by
 * the control that has focus: browser Back and Forward, a run opened from inside
 * the detail (its parent, a lineage neighbour), and, on a narrow screen, the step
 * between the list and the detail, which are then shown one at a time.
 *
 * The rule is one: focus follows the selection only when its own element is gone
 * (or hidden), or was itself the selected row. Whatever else the user is on, a
 * search box for instance, keeps it.
 */
import { useCallback, useEffect, useRef } from 'react';

export const RUN_DETAIL_ID = 'run-detail';
export const EVENT_LIST_ID = 'run-event-list';

/** Below Tailwind's `lg` the Runs view shows the list or the run, not both. */
export function oneStepAtATime(): boolean {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    && window.matchMedia('(max-width: 1023px)').matches;
}

/** A virtual row is drawn some frames after the list scrolls to it. */
const ROW_WAIT_MS = 16;
const ROW_WAITS = 30;

interface Pending {
  /** The selection this waits for; dropped when the URL moved on. */
  run: string;
  event: string;
  /** `detail`: the open run; `row`: its row; `closed`: the row of the run just closed. */
  to: 'detail' | 'row' | 'closed';
  /** The run whose row `closed` returns to. */
  closed: string;
  /** Go on to the event list once it is drawn (Back and Forward between events). */
  events: boolean;
}

function urlSelection(): { run: string; event: string } {
  const q = new URLSearchParams(window.location.search);
  return { run: q.get('run') ?? '', event: q.get('event') ?? '' };
}

function detail(): HTMLElement | null {
  return document.getElementById(RUN_DETAIL_ID);
}

/** Focus is nowhere useful: on the page, on a removed element or on a hidden one. */
function focusIsLost(runOpen: boolean): boolean {
  const active = document.activeElement;
  if (!active || active === document.body || !active.isConnected) return true;
  if (active.id === 'main-content' || active.id === RUN_DETAIL_ID) return true;
  if (!oneStepAtATime()) return false;
  return runOpen ? !!active.closest('[data-runs-list]') : !!detail()?.contains(active);
}

function rowOf(runId: string): HTMLElement | undefined {
  return Array.from(document.querySelectorAll<HTMLElement>('[data-run-row]'))
    .find(el => el.dataset.runRow === runId);
}

export interface RunFocusInput {
  /** The run on screen and the selection the view has read from the URL. */
  selectedId: string | null;
  run: string;
  event: string;
  /** The run detail, or why there is none, is on screen. */
  settled: boolean;
  /** Scroll the list to a run; false when it is not in the list. */
  revealRow: (runId: string) => boolean;
}

export function useRunFocus(input: RunFocusInput): {
  /** Call before a run is opened by the user. */
  opening: (runId: string) => void;
  /** Call before the open run is closed by the user. */
  closing: (runId: string) => void;
} {
  const now = useRef(input);
  now.current = input;
  const pending = useRef<Pending | null>(null);
  const waiting = useRef(0);

  const stopWaiting = useCallback(() => { window.clearTimeout(waiting.current); }, []);

  const focusRow = useCallback((runId: string, fallback: HTMLElement | null) => {
    const from = document.activeElement;
    if (!now.current.revealRow(runId)) { fallback?.focus(); return; }
    let left = ROW_WAITS;
    const look = () => {
      // The user went elsewhere meanwhile.
      if (document.activeElement !== from && !focusIsLost(now.current.selectedId !== null)) return;
      const row = rowOf(runId);
      if (row) row.focus();
      else if (left-- > 0) waiting.current = window.setTimeout(look, ROW_WAIT_MS);
      else fallback?.focus();
    };
    look();
  }, []);

  // After every render: the selection arrives in several (the URL, the run, its records).
  useEffect(() => {
    const p = pending.current;
    if (!p) return;
    const url = urlSelection();
    if (url.run !== p.run || url.event !== p.event) { pending.current = null; return; }
    const { selectedId, run, event, settled } = now.current;
    if (run !== p.run || event !== p.event || (selectedId ?? '') !== p.run) return;
    const list = document.getElementById(EVENT_LIST_ID);
    if (p.to === 'row') {
      pending.current = null;
      focusRow(p.run, null);
    } else if (!focusIsLost(p.run !== '')) {
      pending.current = null;
      if (list && list === document.activeElement) showSelected(list);
    } else if (p.to === 'closed') {
      pending.current = null;
      focusRow(p.closed, document.getElementById('main-content'));
    } else {
      const section = detail();
      if (p.events && list) {
        pending.current = null;
        list.focus();
        showSelected(list);
        return;
      }
      if (section && section !== document.activeElement) section.focus();
      if (!p.events || settled) pending.current = null;
    }
  });

  useEffect(() => {
    const onPop = () => {
      stopWaiting();
      const { run, event } = urlSelection();
      const was = now.current;
      if (run === was.run && event === was.event) return;
      const onRow = !!document.activeElement?.closest('[data-run-row]');
      const to = run === '' ? 'closed' : onRow && run !== was.run && !oneStepAtATime() ? 'row' : 'detail';
      pending.current = { run, event, to, closed: was.run, events: true };
    };
    // Capture: before the listeners that make React replace the focused element.
    window.addEventListener('popstate', onPop, true);
    return () => { window.removeEventListener('popstate', onPop, true); stopWaiting(); };
  }, [stopWaiting]);

  const opening = useCallback((runId: string) => {
    stopWaiting();
    pending.current = oneStepAtATime() || detail()?.contains(document.activeElement)
      ? { run: runId, event: '', to: 'detail', closed: '', events: false }
      : null;
  }, [stopWaiting]);
  const closing = useCallback((runId: string) => {
    stopWaiting();
    pending.current = { run: '', event: '', to: 'closed', closed: runId, events: false };
  }, [stopWaiting]);
  return { opening, closing };
}

function showSelected(list: HTMLElement): void {
  const option = list.querySelector<HTMLElement>('[role="option"][aria-selected="true"]');
  if (option && typeof option.scrollIntoView === 'function') option.scrollIntoView({ block: 'nearest' });
}
