/**
 * Several runs against one baseline (issue #270). The server compares two runs
 * at a time; this only lays those answers side by side. A row is one baseline
 * call, found in each answer by its record id: the engine lists matched calls
 * first, so a position means something else in every comparison. A call with no
 * id of its own is counted, never placed by guess.
 */
import { isPart, type AlignedComparison, type AlignedRow, type StreamKey } from './alignedComparison';

export interface MultiRow {
  /** The baseline record id. */
  id: string;
  toolName: string | null;
  /** Per run, its pair for this baseline call; null when its answer lists none. */
  cells: Array<AlignedRow | null>;
}

export interface MultiStream {
  rows: MultiRow[];
  /** Per run: the pairs with a baseline call that are in no row. */
  unplaced: Array<{ pairs: number; differing: number }>;
  /** Per run: the calls the baseline does not have. */
  added: AlignedRow[][];
}

/** Ids more than one of these rows carries on a side. */
export function sharedIds(rows: readonly AlignedRow[], side: 'idA' | 'idB'): Set<string> {
  const seen = new Set<string>();
  const shared = new Set<string>();
  for (const row of rows) {
    const id = row[side];
    if (id === null) continue;
    if (seen.has(id)) shared.add(id);
    seen.add(id);
  }
  return shared;
}

/** `comparisons` are baseline → run, in column order; null for one not answered. */
export function alignRuns(stream: StreamKey, comparisons: ReadonlyArray<AlignedComparison | null>): MultiStream {
  const answered = comparisons.map(c => c?.rows[stream] ?? []);
  // Shared in one answer is shared for all: the baseline is the same capsule.
  const ambiguous = new Set(answered.flatMap(rows => [...sharedIds(rows.filter(r => r.verdict !== 'added'), 'idA')]));
  const byId = new Map<string, MultiRow>();
  const unplaced = comparisons.map(() => ({ pairs: 0, differing: 0 }));
  const added: AlignedRow[][] = comparisons.map(() => []);
  answered.forEach((rows, column) => {
    for (const row of rows) {
      if (row.verdict === 'added') { added[column].push(row); continue; }
      if (row.idA === null || ambiguous.has(row.idA)) {
        unplaced[column].pairs += 1;
        if (row.verdict !== 'unchanged') unplaced[column].differing += 1;
        continue;
      }
      let line = byId.get(row.idA);
      if (!line) {
        line = { id: row.idA, toolName: row.toolName, cells: comparisons.map(() => null) };
        byId.set(row.idA, line);
      }
      line.cells[column] = row;
    }
  });
  return { rows: [...byId.values()], unplaced, added };
}

/** True when the run's pair for a call may be on a page that is not loaded. */
export function mayBeUnloaded(comparison: AlignedComparison | null, stream: StreamKey): boolean {
  return comparison?.part != null && isPart(comparison.part[stream]);
}

/** True unless every answered run has this call unchanged, as far as its pairs are loaded. */
export function rowDiffers(row: MultiRow, comparisons: ReadonlyArray<AlignedComparison | null>, stream: StreamKey): boolean {
  return row.cells.some((cell, column) => {
    const comparison = comparisons[column];
    if (comparison === null || (cell === null && mayBeUnloaded(comparison, stream))) return false;
    return cell?.verdict !== 'unchanged';
  });
}

/** How many calls only this run has: the server's count when not every pair is loaded. */
export function addedCount(comparison: AlignedComparison, stream: StreamKey, listed: readonly AlignedRow[]): number {
  return comparison.part?.[stream].added ?? listed.length;
}
