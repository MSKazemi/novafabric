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

function currentPair(): DiffPair {
  return typeof window === 'undefined' ? { a: '', b: '' } : parseDiffPair(window.location.search);
}

/**
 * A/B run ids backed by the URL. `setPair(next, { push: true })` records a committed
 * choice (picking a suggested pair, swap) as a history entry; the default replaces the
 * entry, which suits typing. Back/Forward update the returned pair.
 */
export function useDiffPairUrl(): [DiffPair, (next: DiffPair, opts?: { push?: boolean }) => void] {
  const [pair, setPairState] = useState<DiffPair>(currentPair);

  const setPair = useCallback((next: DiffPair, opts: { push?: boolean } = {}) => {
    setPairState(prev => (prev.a === next.a && prev.b === next.b ? prev : next));
    if (typeof window === 'undefined') return;
    const qs = withDiffPair(window.location.search, next);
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
