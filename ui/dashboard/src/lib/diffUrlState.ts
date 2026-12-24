/**
 * Diff tab A/B selection in the URL (issue #270). The pair travels as `?run_a=` and
 * `?run_b=` (the same params a deep link already used), ids only, never a token.
 * `parseDiffPair` / `withDiffPair` are pure so the encoding is unit-testable; the
 * hook adds history and Back/Forward handling on top.
 */
import { useCallback, useEffect, useState } from 'react';
import { isValidRunId } from './investigationContext';
import { URL_STATE_CHANGED } from './useUrlState';

export interface DiffPair {
  a: string;
  b: string;
}

const KEY_A = 'run_a';
const KEY_B = 'run_b';
/** The runs of a several-run comparison, baseline first. */
const KEY_LIST = 'run_ids';

/** The usable run ids of `?run_ids=`, each once, in order. */
export function parseRunIds(search: string): string[] {
  const raw = new URLSearchParams(search).get(KEY_LIST);
  return raw ? [...new Set(raw.split(',').filter(id => id !== '' && isValidRunId(id)))] : [];
}

/** Read the pair from a query string. An unusable id (path separator, control char,
 * too long) reads as empty, so a hostile link never reaches the server. */
export function parseDiffPair(search: string): DiffPair {
  const params = new URLSearchParams(search);
  const pick = (key: string): string => {
    const raw = params.get(key) ?? '';
    return raw !== '' && isValidRunId(raw) ? raw : '';
  };
  return { a: pick(KEY_A), b: pick(KEY_B) };
}

/** Return `search` with the pair written in; other params are kept, empty ids removed. */
export function withDiffPair(search: string, pair: DiffPair): string {
  const params = new URLSearchParams(search);
  for (const [key, value] of [[KEY_A, pair.a], [KEY_B, pair.b]] as const) {
    if (value) params.set(key, value);
    else params.delete(key);
  }
  return params.toString();
}

/**
 * A link that opens the comparison of `pair` and carries nothing else: the two ids, never
 * a token or a filter. Null when an id cannot travel in a link.
 */
export function diffHref(
  pair: DiffPair,
  pathname: string = typeof window === 'undefined' ? '/dashboard/' : window.location.pathname,
): string | null {
  if (!isValidRunId(pair.a) || !isValidRunId(pair.b)) return null;
  return `${pathname}?${withDiffPair('tab=diff', pair)}`;
}

function currentPair(): DiffPair {
  return typeof window === 'undefined' ? { a: '', b: '' } : parseDiffPair(window.location.search);
}

/**
 * A/B run ids backed by the URL. `setPair(next, { push: true })` records a committed
 * choice (picking a suggested pair, swap) as a history entry; the default replaces the
 * entry, which suits typing. `endsRunList` drops `?run_ids=` in the same entry,
 * for the step from several runs to a pair. Back/Forward update the returned pair.
 */
interface SetPairOptions {
  push?: boolean;
  endsRunList?: boolean;
}

export function useDiffPairUrl(): [DiffPair, (next: DiffPair, opts?: SetPairOptions) => void] {
  const [pair, setPairState] = useState<DiffPair>(currentPair);

  const setPair = useCallback((next: DiffPair, opts: SetPairOptions = {}) => {
    setPairState(prev => (prev.a === next.a && prev.b === next.b ? prev : next));
    if (typeof window === 'undefined') return;
    const params = new URLSearchParams(withDiffPair(window.location.search, next));
    if (opts.endsRunList) params.delete(KEY_LIST);
    const qs = params.toString();
    const url = window.location.pathname + (qs ? `?${qs}` : '') + window.location.hash;
    if (url === window.location.pathname + window.location.search + window.location.hash) return;
    if (opts.push) window.history.pushState({}, '', url);
    else window.history.replaceState({}, '', url);
  }, []);

  useEffect(() => {
    const onNav = () => {
      const next = currentPair();
      setPairState(prev => (prev.a === next.a && prev.b === next.b ? prev : next));
    };
    window.addEventListener('popstate', onNav);
    window.addEventListener(URL_STATE_CHANGED, onNav);
    return () => {
      window.removeEventListener('popstate', onNav);
      window.removeEventListener(URL_STATE_CHANGED, onNav);
    };
  }, []);

  return [pair, setPair];
}

/**
 * What brings the comparison back after a visit to another tab: the two run ids
 * and nothing else (#270). The report and the records are asked from the server
 * again, so no run content is kept in web storage, and a run that has since been
 * refused or deleted is said so instead of being shown from a copy.
 */
const SESSION_KEY = 'nova_diff_last';

export function rememberDiffPair(pair: DiffPair): void {
  try {
    sessionStorage.setItem(SESSION_KEY, JSON.stringify({ fromId: pair.a, toId: pair.b }));
  } catch {
    // Storage full or unavailable: never leave an earlier pair to be restored as this one.
    forgetDiffPair();
  }
}

export function forgetDiffPair(): void {
  try { sessionStorage.removeItem(SESSION_KEY); } catch { /* storage unavailable */ }
}

/**
 * The remembered pair, or null. Whatever is stored is reduced to the two ids on
 * the way, and an unusable entry is removed.
 */
export function recallDiffPair(): DiffPair | null {
  let pair: DiffPair | null = null;
  try {
    const stored: unknown = JSON.parse(sessionStorage.getItem(SESSION_KEY) ?? 'null');
    const { fromId, toId } = (stored ?? {}) as { fromId?: unknown; toId?: unknown };
    if (typeof fromId === 'string' && typeof toId === 'string' && isValidRunId(fromId) && isValidRunId(toId)) {
      pair = { a: fromId, b: toId };
    }
  } catch { /* not JSON, or storage unavailable */ }
  if (pair) rememberDiffPair(pair);
  else forgetDiffPair();
  return pair;
}
