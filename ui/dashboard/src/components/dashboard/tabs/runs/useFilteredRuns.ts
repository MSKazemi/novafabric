/**
 * Data layer for the filter bar: when a filter is applied, the run list comes
 * from `GET /api/filter/runs` (ADR-0232 D1 + ADR-0233) instead of the cursor
 * search. Inactive (empty filter) → no request, `result` null.
 */
import { useEffect, useState } from 'react';
import { api, type FilterRunsResult } from '../../../../lib/api';
import { askIndexed, queryFailureText } from '../../../../lib/queryFailure';
import type { FilterScope } from './viewState';

/** Inclusive end-of-day for a `YYYY-MM-DD` date input. */
export function endOfDay(date: string): string | undefined {
  return date ? `${date}T23:59:59Z` : undefined;
}

export function useFilteredRuns({
  filter,
  scope,
  since,
  until,
  refreshTick,
  fetcher = api.filterRuns,
}: {
  filter: string;
  scope: FilterScope;
  since: string;
  until: string;
  refreshTick: number;
  fetcher?: typeof api.filterRuns;
}): { result: FilterRunsResult | null; loading: boolean; waiting: string | null; error: string | null } {
  const [result, setResult] = useState<FilterRunsResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [waiting, setWaiting] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!filter) { setResult(null); setError(null); setWaiting(null); setLoading(false); return; }
    // A replaced or abandoned filter cancels its request; its late answer is ignored.
    const abort = new AbortController();
    setLoading(true);
    setWaiting(null);
    setError(null);
    askIndexed(() => fetcher({
      f: filter,
      scope,
      since: since || undefined,
      until: endOfDay(until),
      limit: 200,
    }, abort.signal), () => !abort.signal.aborted, setWaiting)
      .then(r => { if (!abort.signal.aborted) setResult(r); })
      .catch(e => { if (!abort.signal.aborted) { setResult(null); setError(queryFailureText(e)); } })
      .finally(() => { if (!abort.signal.aborted) setLoading(false); });
    return () => abort.abort();
  }, [filter, scope, since, until, refreshTick, fetcher]);

  return { result, loading, waiting, error };
}
