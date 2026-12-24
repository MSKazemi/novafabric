/**
 * Reading a comparison and its runs in parts. `GET /api/diff` and
 * `GET /api/runs/{id}` slice each of their lists by one `offset` and `limit` and
 * say in `page` how long each list is. The counts, the verdict and the first
 * divergence beside a page of a comparison are of the whole comparison.
 *
 * Only first parts are ever held: page after page from the start, so an item's
 * place in a merged list is its place in the whole one.
 */
import type { FullCapsule } from './api';

/**
 * Items of each list per page. Most runs hold fewer calls and spans than this, so
 * they arrive whole. The server compares the two runs again for every page.
 */
export const DIFF_PAGE_ITEMS = 2_000;
/** The most the server gives in one page. */
export const MAX_PAGE_ITEMS = 10_000;

export interface Page {
  offset: number;
  limit: number;
  totals: Record<string, number>;
}

type Obj = Record<string, unknown>;
const asObj = (v: unknown): Obj => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Obj) : {});
const asList = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);

/** The `page` of an answer; null when the server sent the whole (as an older one always does). */
export function pageOf(answer: unknown): Page | null {
  const { offset, limit, totals } = asObj(asObj(answer).page);
  if (typeof offset !== 'number' || typeof limit !== 'number') return null;
  return { offset, limit, totals: asObj(totals) as Record<string, number> };
}

/** Where the next page starts, or null when every one of `lists` is complete. */
export function nextOffset(answer: unknown, lists: readonly string[]): number | null {
  const page = pageOf(answer);
  if (!page) return null;
  const end = page.offset + page.limit;
  return lists.some(name => (page.totals[name] ?? 0) > end) ? end : null;
}

/** What two answers must share to be parts of one read. */
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/** The page both parts make together; null when `next` does not follow `held` in the same lists. */
function joined(held: unknown, next: unknown): Page | null {
  const [a, b] = [pageOf(held), pageOf(next)];
  if (!a || !b || b.offset !== a.offset + a.limit || !same(a.totals, b.totals)) return null;
  return { offset: a.offset, limit: a.limit + b.limit, totals: a.totals };
}

const PAIR_LISTS = [['model_calls', 'model_call_pairs'], ['tool_calls', 'tool_call_pairs']] as const;
/** Said of the whole comparison in every page of it. */
const WHOLE = ['summary', 'has_changes', 'complete', 'skipped_malformed_lines', 'content_not_comparable', 'approximate_alignment'];

/**
 * A comparison with its next page added, or null when the two answers are not of
 * the same comparison: a run changed between them.
 */
export function joinDiffPages(held: unknown, next: unknown): Obj | null {
  const page = joined(held, next);
  const [a, b] = [asObj(held), asObj(next)];
  const [reportA, reportB] = [asObj(a.report), asObj(b.report)];
  if (!page || WHOLE.some(key => !same(a[key], b[key])) || !same(reportA.first_divergence, reportB.first_divergence)) return null;
  const report: Obj = { ...reportA };
  const sections: Obj = { ...asObj(a.sections) };
  for (const [stream, list] of PAIR_LISTS) {
    const pairs = [...asList(reportA[list]), ...asList(reportB[list])];
    report[list] = pairs;
    sections[stream] = { ...asObj(sections[stream]), pairs };
  }
  return { ...a, report, sections, page };
}

const RUN_LISTS = ['trace', 'model_calls', 'transport_model_calls', 'tool_calls', 'lineage', 'assets'] as const;

/** A run with its next page of records added, or null when the run changed between the two reads. */
export function joinRunPages(held: FullCapsule, next: FullCapsule): FullCapsule | null {
  const page = joined(held, next);
  if (!page) return null;
  const lists = Object.fromEntries(RUN_LISTS.map(name => [name, [...(held[name] ?? []), ...(next[name] ?? [])]]));
  return { ...held, ...lists, page };
}
