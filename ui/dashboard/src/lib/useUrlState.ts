/**
 * Sync a piece of UI state to a URL query parameter so tabs are deep-linkable,
 * shareable, and survive back/forward. Mirrors the manual ?run_ids= handling
 * DiffTab already does, generalized for any tab/filter.
 *
 * ADR-0232 D2 — "Browser Back is a first-class undo": pass `{ push: true }` for
 * deliberate, committed view changes (applying a filter, changing scope) so
 * each one is a history entry; the default `replaceState` suits high-frequency
 * changes (keyboard selection, typing) that would otherwise flood history.
 */
import { useCallback, useEffect, useRef, useState } from 'react';

/** Internal URL writes do not produce browser popstate events. Notify mounted
 * useUrlState consumers when a cross-component navigation changes the query. */
export const URL_STATE_CHANGED = 'novafabric:urlstatechange';

export function notifyUrlStateChanged(): void {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new Event(URL_STATE_CHANGED));
  }
}

function readParam(key: string): string | null {
  if (typeof window === 'undefined') return null;
  return new URLSearchParams(window.location.search).get(key);
}

/**
 * How a URL write enters the browser history.
 *
 * - `push`: one deliberate choice (a click, an applied filter); Back undoes it.
 * - `replace`: rewrites the current entry (typing, a view switch).
 * - `{ browse: name }`: stepping through many values with the keyboard (rows of a
 *   list, the parts of a date). The first step adds an entry, so Back returns to
 *   what was chosen before; the next steps of the same `name` rewrite that entry.
 *   No timer decides when a choice "settles": any other write ends the series.
 */
export type HistoryMode = 'push' | 'replace' | { browse: string };

/** `history.state` key naming the series of steps the current entry belongs to. */
const BROWSE_STATE_KEY = 'novafabricBrowse';

function historyState(): Record<string, unknown> {
  const state: unknown = window.history.state;
  return state && typeof state === 'object' ? (state as Record<string, unknown>) : {};
}

/** Write several query parameters as one history change; null or '' removes a key. */
export function writeUrlParams(updates: Record<string, string | null>, mode: HistoryMode): void {
  if (typeof window === 'undefined') return;
  const params = new URLSearchParams(window.location.search);
  const before = params.toString();
  for (const [key, value] of Object.entries(updates)) {
    if (value === null || value === '') params.delete(key);
    else params.set(key, value);
  }
  const qs = params.toString();
  // Compared as parameters: a link may spell the same value with other escapes.
  if (qs === before) return;
  const url = window.location.pathname + (qs ? `?${qs}` : '') + window.location.hash;
  if (mode === 'push') window.history.pushState({}, '', url);
  else if (mode === 'replace') window.history.replaceState({}, '', url);
  else if (historyState()[BROWSE_STATE_KEY] === mode.browse) {
    window.history.replaceState({ [BROWSE_STATE_KEY]: mode.browse }, '', url);
  } else window.history.pushState({ [BROWSE_STATE_KEY]: mode.browse }, '', url);
}

/** End a series of steps (its field was left): the next step is a new entry. */
export function endUrlBrowse(): void {
  if (typeof window === 'undefined') return;
  const { [BROWSE_STATE_KEY]: series, ...rest } = historyState();
  if (series !== undefined) window.history.replaceState(rest, '', window.location.href);
}

/** Callbacks of `useBeforeHistoryMove`, and the last Back or Forward they were told of. */
const beforeMove = new Set<() => void>();
let toldOf: Event | null = null;

/**
 * Runs `callback` on Back and Forward while the page still shows the entry that is
 * being left: before the first `useUrlState` follows the URL.
 *
 * `useUrlState` calls it, because the order of listeners cannot be relied on. On
 * `window` itself Chromium calls them in the order they were added, capture or not,
 * and React draws the new state between two of them.
 */
export function useBeforeHistoryMove(callback: () => void): void {
  const latest = useRef(callback);
  latest.current = callback;
  useEffect(() => {
    const run = () => latest.current();
    beforeMove.add(run);
    return () => { beforeMove.delete(run); };
  }, []);
}

export interface UrlStateOptions {
  /** Record the change as a new history entry (Back undoes it). */
  push?: boolean;
  /** Record a series of changes to this key as one history entry. */
  browse?: boolean;
}

/**
 * String-valued URL state. `defaultValue` is used when the param is absent and
 * the param is omitted from the URL whenever the value equals the default
 * (keeps URLs clean).
 */
export function useUrlState(
  key: string,
  defaultValue = '',
  options: UrlStateOptions = {},
): [string, (next: string) => void] {
  const [value, setValue] = useState<string>(() => readParam(key) ?? defaultValue);
  const push = options.push === true;
  const browse = options.browse === true;

  const set = useCallback((next: string) => {
    setValue(next);
    writeUrlParams(
      { [key]: next === defaultValue ? null : next },
      browse ? { browse: key } : push ? 'push' : 'replace',
    );
  }, [key, defaultValue, push, browse]);

  // Reflect external history navigation (back/forward) into local state.
  useEffect(() => {
    function onPop(e: Event) {
      if (e.type === 'popstate' && e !== toldOf) {
        toldOf = e;
        beforeMove.forEach(run => run());
      }
      setValue(readParam(key) ?? defaultValue);
    }
    window.addEventListener('popstate', onPop);
    window.addEventListener(URL_STATE_CHANGED, onPop);
    return () => {
      window.removeEventListener('popstate', onPop);
      window.removeEventListener(URL_STATE_CHANGED, onPop);
    };
  }, [key, defaultValue]);

  return [value, set];
}
