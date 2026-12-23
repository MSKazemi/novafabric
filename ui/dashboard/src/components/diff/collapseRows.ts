/**
 * Long-trace windowing for the aligned comparison (issue #270, fourth slice).
 *
 * A diff can list thousands of aligned pairs, nearly all unchanged. Mounting one
 * table row per pair makes the page slow for no reader benefit, so a long run of
 * consecutive *unchanged* pairs is shown as one "hidden" gap with a button that
 * reveals a bounded chunk at a time.
 *
 * Rules that keep the view truthful:
 * - only `unchanged` pairs are ever hidden; every changed, added, removed and
 *   not-compared pair (and so the first divergence) is always an item of kind `row`;
 * - the pairs' verdicts are the server's and are not touched; this only decides
 *   what is mounted;
 * - a gap states its first and last pair number and its size, and the table
 *   caption still counts every pair.
 */
import { isDifference, type AlignedRow } from './alignedComparison';

/** A run of at least this many consecutive unchanged pairs collapses into a gap. */
export const COLLAPSE_MIN = 50;
/** One click on a gap reveals at most this many of its pairs. */
export const REVEAL_CHUNK = 200;

export type RowItem = { kind: 'row'; row: AlignedRow };
export type GapItem = {
  kind: 'gap';
  /** Stable per gap: the position of the run's first pair, which never changes. */
  id: string;
  /** Pair number of the first hidden pair. */
  from: number;
  /** Pair number of the last hidden pair. */
  to: number;
  /** Number of hidden pairs. */
  count: number;
};
export type WindowItem = RowItem | GapItem;

/**
 * Items to mount for one stream, in alignment order.
 *
 * `revealed` maps a gap id to how many of that run's leading pairs the user has
 * opened; a missing id means none. Pass `{}` for the initial view.
 */
export function collapseUnchanged(rows: AlignedRow[], revealed: Record<string, number>): WindowItem[] {
  const items: WindowItem[] = [];
  let i = 0;
  while (i < rows.length) {
    if (rows[i].verdict !== 'unchanged') {
      items.push({ kind: 'row', row: rows[i] });
      i += 1;
      continue;
    }
    let end = i;
    while (end < rows.length && rows[end].verdict === 'unchanged') end += 1;
    const length = end - i;
    if (length < COLLAPSE_MIN) {
      for (let k = i; k < end; k += 1) items.push({ kind: 'row', row: rows[k] });
    } else {
      const id = `${rows[i].stream}-gap-${rows[i].position}`;
      const open = Math.max(0, Math.min(length, Math.floor(revealed[id] ?? 0)));
      for (let k = i; k < i + open; k += 1) items.push({ kind: 'row', row: rows[k] });
      if (open < length) {
        items.push({ kind: 'gap', id, from: rows[i + open].position, to: rows[end - 1].position, count: length - open });
      }
    }
    i = end;
  }
  return items;
}

/**
 * Rows of one stream table drawn at a time. Differing pairs are never folded
 * into a gap, so a trace where most pairs differ is bounded by this window.
 */
export const WINDOW_ROWS = 300;

/**
 * Where the window of `size` items must start so that item `index` of a list of
 * `length` is in it: unchanged when it already is, else centred on the item.
 */
export function windowStartFor(start: number, index: number, length: number, size: number): number {
  if (length <= size) return 0;
  if (index >= start && index < start + size) return start;
  return Math.max(0, Math.min(length - size, index - Math.floor(size / 2)));
}

/** How many pairs a slice of items stands for, how many differ and how many were not compared. */
export function tallyItems(items: readonly WindowItem[]): { pairs: number; differing: number; notCompared: number } {
  let pairs = 0;
  let differing = 0;
  let notCompared = 0;
  for (const item of items) {
    if (item.kind === 'gap') pairs += item.count;
    else {
      pairs += 1;
      if (isDifference(item.row)) differing += 1;
      else if (item.row.verdict === 'not_compared') notCompared += 1;
    }
  }
  return { pairs, differing, notCompared };
}
