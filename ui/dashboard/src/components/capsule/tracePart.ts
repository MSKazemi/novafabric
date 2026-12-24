/**
 * A trace of which only the first records are loaded. The tabs get the loaded
 * records plus this, so no count, search or empty state reads as the whole run's.
 */
export interface TracePart {
  /** Records the run has, loaded or not. */
  totals: { spans: number; modelCalls: number; toolCalls: number };
  /** Loads the next part; without it the part is only said. */
  more?: { load: () => void; loading: boolean; error: string | null };
}

const fmt = (n: number) => n.toLocaleString('en-US');

/** `600` when every record is loaded, `600 of 3,000 loaded` when not. */
export function loadedCount(held: number, total: number | undefined): string {
  return total !== undefined && total > held ? `${fmt(held)} of ${fmt(total)} loaded` : String(held);
}

/** "Showing the first 1,000 of 3,000 model calls and …": the lists that are loaded in part. */
export function describeTracePart(
  part: TracePart, held: { spans: number; modelCalls: number; toolCalls: number },
): string {
  const lists = ([['modelCalls', 'model calls'], ['toolCalls', 'tool calls'], ['spans', 'trace spans']] as const)
    .filter(([list]) => part.totals[list] > held[list])
    .map(([list, noun]) => `the first ${fmt(held[list])} of ${fmt(part.totals[list])} ${noun}`);
  return `Showing ${lists.length > 2 ? `${lists.slice(0, -1).join(', ')} and ${lists.at(-1)}` : lists.join(' and ')}.`;
}
