/**
 * Reading a long run in parts (ADR-0339). `GET /api/runs/{id}?limit=&offset=`
 * returns the same slice of every record list and, in `page.totals`, how long
 * each list is. The Runs view shows the first part at once, reads on by itself
 * up to {@link AUTO_RECORDS} records per list, and past that asks the user.
 *
 * A held run is one `FullCapsule` whose `page.limit` is how far every list has
 * been read. Without `page` the run was read whole (a server that does not page
 * ignores the parameters). Pure functions only.
 */
import type { FullCapsule } from '../../../../lib/api';

/** Records of each list in the first part: what the first screen needs. */
export const FIRST_RECORDS = 1_000;
/** Read without asking, and per "Load more" after that. The server's largest part. */
export const AUTO_RECORDS = 10_000;

export type PagedList = 'trace' | 'model_calls' | 'transport_model_calls' | 'tool_calls' | 'lineage' | 'assets';

const LIST_NAMES: Record<PagedList, [one: string, many: string]> = {
  model_calls: ['model call', 'model calls'],
  transport_model_calls: ['HTTP attempt', 'HTTP attempts'],
  tool_calls: ['tool call', 'tool calls'],
  trace: ['trace span', 'trace spans'],
  lineage: ['lineage record', 'lineage records'],
  assets: ['asset record', 'asset records'],
};
const PAGED_LISTS = Object.keys(LIST_NAMES) as PagedList[];
/** The lists whose records are the events of a run. */
const CALL_LISTS: PagedList[] = ['model_calls', 'transport_model_calls', 'tool_calls'];

function held(capsule: FullCapsule, list: PagedList): number {
  const records: unknown = capsule[list];
  return Array.isArray(records) ? records.length : 0;
}

/** How many records the run has in this list: the server's total, else what is held. */
export function totalOf(capsule: FullCapsule, list: PagedList): number {
  const total: unknown = capsule.page?.totals?.[list];
  return typeof total === 'number' && Number.isFinite(total) ? total : held(capsule, list);
}

/** How far every list has been read, or null when the run was read whole. */
export function readUpTo(capsule: FullCapsule): number | null {
  const { page } = capsule;
  return page && typeof page.limit === 'number' ? page.offset + page.limit : null;
}

export interface UnloadedList {
  list: PagedList;
  held: number;
  total: number;
  /** `1 tool call`, `2 tool calls`: the noun for `total`. */
  noun: string;
}

/** The lists with records that have not been read yet; empty when the run is whole. */
export function unloadedLists(capsule: FullCapsule): UnloadedList[] {
  const upTo = readUpTo(capsule);
  if (upTo === null) return [];
  return PAGED_LISTS
    .map(list => ({ list, held: held(capsule, list), total: totalOf(capsule, list) }))
    .filter(l => l.total > upTo)
    .map(l => ({ ...l, noun: LIST_NAMES[l.list][l.total === 1 ? 0 : 1] }));
}

/** How many call records (the events of the run) have not been read yet. */
export function unloadedCalls(capsule: FullCapsule): number {
  return unloadedLists(capsule)
    .filter(l => CALL_LISTS.includes(l.list))
    .reduce((n, l) => n + l.total - l.held, 0);
}

/**
 * `run` with the next part added, or null when the two parts are not of one state
 * of the run: a list got shorter, or the server stopped paging. A list that grew
 * is fine, records are only appended while a run is captured.
 */
export function addPart(run: FullCapsule, part: FullCapsule): FullCapsule | null {
  const from = readUpTo(run);
  const upTo = readUpTo(part);
  if (from === null || upTo === null || part.run_id !== run.run_id || part.page?.offset !== from) return null;
  if (PAGED_LISTS.some(list => totalOf(part, list) < totalOf(run, list))) return null;
  const joined: FullCapsule = { ...part, page: { offset: 0, limit: upTo, totals: part.page.totals } };
  for (const list of PAGED_LISTS) {
    if (run[list] || part[list]) joined[list] = [...(run[list] ?? []), ...(part[list] ?? [])];
  }
  return joined;
}
