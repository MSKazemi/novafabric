/**
 * "Find in trace" for a list that draws only the rows in view: the browser's
 * own find cannot see a row that is not in the page. Pure functions only.
 */

/** More rows than this and a trace tab draws only those in view. */
export const WINDOW_ABOVE = 200;

/** Indexes of the rows whose (lower-cased) text holds `query`, in row order. */
export function matchingRows(texts: readonly string[], query: string): number[] {
  const q = query.trim().toLowerCase();
  if (!q) return [];
  const hits: number[] = [];
  texts.forEach((text, i) => { if (text.includes(q)) hits.push(i); });
  return hits;
}

/**
 * The match after (`step` 1) or before (-1) row `from`, going round at the
 * ends. `from` need not be a match itself. -1 when there is none.
 */
export function stepMatch(matches: readonly number[], from: number, step: 1 | -1): number {
  if (matches.length === 0) return -1;
  if (step === 1) return matches.find(i => i > from) ?? matches[0];
  for (let k = matches.length - 1; k >= 0; k--) if (matches[k] < from) return matches[k];
  return matches[matches.length - 1];
}

/** Row a movement key goes to from row `from`, or null when the key moves nothing. */
export function rowForKey(key: string, from: number, count: number, page: number): number | null {
  const to = key === 'ArrowDown' ? from + 1
    : key === 'ArrowUp' ? from - 1
    : key === 'PageDown' ? from + Math.max(1, page)
    : key === 'PageUp' ? from - Math.max(1, page)
    : key === 'Home' ? 0
    : key === 'End' ? count - 1
    : null;
  return to === null ? null : Math.max(0, Math.min(count - 1, to));
}

/** `keys` with later duplicates suffixed, so that each names one row. */
export function uniqueKeys(keys: readonly string[]): string[] {
  const seen = new Map<string, number>();
  return keys.map(key => {
    const n = seen.get(key) ?? 0;
    seen.set(key, n + 1);
    return n === 0 ? key : `${key}~~${n}`;
  });
}

/** Where the row `at` is among `keys`, which may have changed since; near its old place when it is gone. */
export function rowOfKey(keys: readonly string[], at: { row: number; key: string }): number {
  if (keys[at.row] === at.key) return at.row;
  const row = keys.indexOf(at.key);
  return row >= 0 ? row : Math.max(0, Math.min(keys.length - 1, at.row));
}

/** `drawn` plus the rows that must stay drawn (selected, focused, found), ascending, each once. */
export function withKept(drawn: readonly number[], keep: readonly number[], count: number): number[] {
  const all = new Set(drawn);
  for (const i of keep) if (i >= 0 && i < count) all.add(i);
  return [...all].sort((a, b) => a - b);
}
