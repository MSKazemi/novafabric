/**
 * The `GET /api/filter/runs` answer, checked before it is shown: the generated
 * type says what the server declares, not what arrived.
 */
import type { FilterRunsResult, RunSummary } from './api';
import type { Scope } from './apiTypes.gen';

const SCOPES: readonly unknown[] = ['node', 'root', 'tree'] satisfies Scope[];
const isCount = (v: unknown): boolean => Number.isInteger(v) && (v as number) >= 0;
const isTexts = (v: unknown): boolean => Array.isArray(v) && v.every(x => typeof x === 'string');

/** What the run list cannot show a run without; `created_at` is what it sorts on. */
const isListable = (i: Partial<RunSummary> | null): boolean =>
  typeof i?.run_id === 'string' && isTexts(i.command)
  && (i.created_at == null || typeof i.created_at === 'string');

/** Null when the envelope is not the declared one; fields the page never reads are not checked. */
export function readFilterRuns(body: unknown): FilterRunsResult | null {
  const r = body as FilterRunsResult | null;
  const unusable = r?.unusable_capsules;
  if (
    !r || !Array.isArray(r.items) || !isCount(r.matched) || !SCOPES.includes(r.scope)
    || typeof r.complete !== 'boolean' || typeof r.truncated !== 'boolean'
    || typeof r.cli_equivalent !== 'string' || !isTexts(r.incomplete_reasons)
    || (unusable !== undefined && !(isCount(unusable?.total) && isTexts(unusable?.capsule_ids)))
  ) return null;

  const items = r.items.filter(isListable);
  const left = r.items.length - items.length;
  const reasons = [...r.incomplete_reasons];
  if (left) reasons.push(`${left} run(s) in the answer could not be read and are not listed`);
  const complete = r.complete && !left;
  // A partial result must not read as a whole one because nothing explains it.
  if (!complete && !reasons.length && !r.truncated && !unusable) reasons.push('the server gave no reason');
  return { ...r, items, complete, incomplete_reasons: reasons };
}
