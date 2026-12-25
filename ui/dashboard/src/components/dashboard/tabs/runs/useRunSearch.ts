/**
 * Data layer for the Runs tab: cursor-paginated search (B-1), SSE live-stream
 * prepend (B-3), and the per-run ClickHouse cost-summary fetch.
 *
 * Extracted from the former RunsTab monolith. The list is bounded to
 * `LIVE_RUNS_MAX` runs and carries a freshness tracker (issue #282). The
 * SSE stream mutates the accumulated list in place (prepend) and deletes
 * filter it, which is why this stays a bespoke hook rather than adopting
 * `usePaginatedQuery` (the shared hook owns its items internally and has no
 * external mutation path).
 *
 * A failed load keeps the runs already listed, labelled stale. A refusal
 * (HTTP 403) does not: on a reload, a "Load more" page, or the live stream's
 * handshake, the list is dropped (`runs` = null), `refusal` holds the server's
 * reason and `error` the shared refusal wording, and the tracker says
 * "access refused — nothing shown". The stream keeps retrying with backoff; its
 * next open reloads the list, and the next successful load restores it.
 *
 * While refused, runs the stream pushes are dropped, not prepended: a stream
 * opened before the refusal stays open (the server checks the token only at the
 * handshake), and prepending to the cleared list would show rows under "access
 * refused". The stream is deliberately not closed: dropping is enough, and the
 * next successful reload is a full first page, so nothing dropped is missed.
 *
 * The stream pushes every new run, whatever is searched for. While a search,
 * status or date filter is applied a pushed run is therefore not prepended: the
 * first page is asked again with the same query, at most once per
 * `LIVE_QUERY_SYNC_MS`, so the server alone decides what matches.
 */
import { useState, useEffect, useCallback, useMemo, useRef, type Dispatch, type SetStateAction } from 'react';
import { api, getConnection, openManagedRunStream, LIVE_UPDATES_UNSUPPORTED, type RunStreamHandle } from '../../../../lib/api';
import type { RunListTruncation, RunSummary } from '../../../../lib/api';
import { authedFetch } from '../../../../lib/authedFetch';
import type { RunCostEntry, StatusFilter } from './types';
import { LIVE_RUNS_MAX, appendBounded, chunk, isAtCap, prependBounded, pruneRecord } from '../../../../lib/boundedList';
import { isRefusal, refusalText, type LiveTracker } from '../../../../lib/freshness';
import { useLiveTracker } from '../../../../lib/useLiveTracker';

const PAGE_SIZE = 50;

/** `/api/runs/cost-summary` answers for at most 100 run ids per request. */
export const COST_SUMMARY_BATCH = 100;

/** While a query is applied, pushed runs are re-asked for at most this often (ms). */
export const LIVE_QUERY_SYNC_MS = 1000;

/**
 * Run ids whose cost still needs fetching: those not asked about yet, plus
 * running runs (their cost is still growing). Finished runs already asked
 * about are not asked again, so a pushed run costs one small request, not a
 * re-fetch of every listed id.
 */
export function costIdsToFetch(
  runs: readonly Pick<RunSummary, 'run_id' | 'status'>[],
  asked: ReadonlySet<string>,
): string[] {
  return runs
    .filter((r) => !asked.has(r.run_id) || r.status === 'running')
    .map((r) => r.run_id);
}

/**
 * The server keeps rows whose `created_at <= until` as a string comparison, so a bare
 * `YYYY-MM-DD` excluded the whole selected day (the client-side filter used end of day).
 * Review frontend-dashboard-19.
 */
export function endOfDay(until: string): string | undefined {
  if (!until) return undefined;
  return /^\d{4}-\d{2}-\d{2}$/.test(until) ? `${until}T23:59:59.999999` : until;
}

export interface RunSearchState {
  runs: RunSummary[] | null;
  setRuns: Dispatch<SetStateAction<RunSummary[] | null>>;
  error: string | null;
  /** The server's reason when the list or its stream was refused (HTTP 403); `runs` was cleared. */
  refusal: string | null;
  /** `runs` answers the search and filters applied now, not the ones before them. */
  settled: boolean;
  totalApprox: number;
  hasMore: boolean;
  loadingMore: boolean;
  liveConnected: boolean;
  /** Why there are no live updates at all (an older server), else null. */
  liveNotice: string | null;
  /** How current the list is (stream + reload state), for `FreshnessIndicator`. */
  liveTracker: LiveTracker;
  /** The list holds `listMax` runs: no further page is loaded, the oldest are dropped. */
  capped: boolean;
  /** The named in-memory maximum for this list (`LIVE_RUNS_MAX`). */
  listMax: number;
  costMap: Record<string, RunCostEntry>;
  /** What the server left unread; `null` when the list is over the whole store. */
  truncation: RunListTruncation | null;
  refresh: () => Promise<void>;
  loadMore: () => Promise<void>;
}

export function useRunSearch({
  search,
  statusFilter,
  since,
  until,
  refreshTick,
  onCountChange,
  selectedRunId = null,
}: {
  search: string;
  statusFilter: StatusFilter;
  since: string;
  until: string;
  refreshTick: number;
  /** undefined: the count is not known (a refused read). */
  onCountChange?: (n: number | undefined) => void;
  /** The selected run is never the one dropped when the list is at its cap. */
  selectedRunId?: string | null;
}): RunSearchState {
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refusal, setRefusal] = useState<string | null>(null);
  const [costMap, setCostMap] = useState<Record<string, RunCostEntry>>({});

  // Cursor-based pagination state (B-1)
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [totalApprox, setTotalApprox] = useState(0);
  const totalApproxRef = useRef(0);
  const [truncation, setTruncation] = useState<RunListTruncation | null>(null);
  const partialRef = useRef(false);
  const onCountChangeRef = useRef(onCountChange);
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  // SSE live indicator (B-3)
  const [liveConnected, setLiveConnected] = useState(false);
  const [liveNotice, setLiveNotice] = useState<string | null>(null);
  const sseRef = useRef<RunStreamHandle | null>(null);
  const [liveTracker, dispatchLive] = useLiveTracker();
  const selectedRef = useRef(selectedRunId);
  useEffect(() => { selectedRef.current = selectedRunId; }, [selectedRunId]);
  // Run ids the cost endpoint has answered for (bounded: pruned to the list).
  const costAskedRef = useRef<Set<string>>(new Set());
  const capped = isAtCap(runs, LIVE_RUNS_MAX);

  // Each refresh starts a new "generation"; a response from an older one is dropped, so
  // typing "ab" cannot end with the results for "a", and a loadMore begun before a filter
  // change cannot append the old filter's page to the new filter's list (review
  // frontend-dashboard-12).
  const generation = useRef(0);

  /** True from a refusal until the next successful load: pushed runs are dropped. */
  const refusedRef = useRef(false);

  /**
   * Drop the list and say why (HTTP 403); a later successful load restores it. A load
   * started before the refusal is stale from here on: its answer is dropped, so the
   * outcome does not depend on which of the two answers arrives first.
   */
  const refuse = useCallback((reason: string) => {
    generation.current += 1;
    refusedRef.current = true;
    setRuns(null);
    setNextCursor(null);
    setHasMore(false);
    // Counts and notices of the list go with it, the sidebar's included.
    setTotalApprox(0);
    totalApproxRef.current = 0;
    setTruncation(null);
    partialRef.current = false;
    onCountChangeRef.current?.(undefined);
    setRefusal(reason);
    setError(refusalText(reason, 'the runs list'));
    dispatchLive({ type: 'refused', at: Date.now() });
  }, [dispatchLive]);

  /** The query of the applied search and filters, as `searchRuns` takes it. */
  const query = useMemo(() => ({
    limit: PAGE_SIZE,
    q: search.trim() || undefined,
    status: statusFilter !== 'all' ? statusFilter : undefined,
    since: since || undefined,
    until: endOfDay(until),
  }), [search, statusFilter, since, until]);
  const [answered, setAnswered] = useState<typeof query | null>(null);
  const queryRef = useRef(query);
  useEffect(() => { queryRef.current = query; }, [query]);
  const runsRef = useRef(runs);
  useEffect(() => { runsRef.current = runs; }, [runs]);

  const refresh = useCallback(async () => {
    const mine = ++generation.current;
    setError(null);
    setNextCursor(null);
    try {
      const r = await api.searchRuns(query);
      if (mine !== generation.current) return;
      refusedRef.current = false;
      setRuns(r.items);
      setAnswered(query);
      setNextCursor(r.next_cursor);
      setTotalApprox(r.total_approx);
      totalApproxRef.current = r.total_approx;
      setHasMore(r.next_cursor !== null);
      setTruncation(r.truncation ?? null);
      partialRef.current = Boolean(r.truncation);
      // A count over part of the store is not the store's count: report none.
      if (!r.truncation) onCountChange?.(r.total_approx);
      setRefusal(null);
      dispatchLive({ type: 'synced', at: Date.now() });
    } catch (e) {
      if (mine === generation.current) {
        if (isRefusal(e)) {
          refuse(e.message);
        } else {
          setRefusal(null);
          setError((e as Error).message);
          dispatchLive({ type: 'sync-failed', at: Date.now() });
        }
      }
    }
  }, [onCountChange, query, dispatchLive, refuse]);
  const refreshRef = useRef(refresh);
  useEffect(() => { refreshRef.current = refresh; }, [refresh]);

  const loadMore = useCallback(async () => {
    if (!nextCursor || loadingMore || capped) return;
    const mine = generation.current;
    setLoadingMore(true);
    try {
      const r = await api.searchRuns({ ...query, cursor: nextCursor });
      if (mine !== generation.current) return; // the list was refreshed meanwhile
      // Bounded (LIVE_RUNS_MAX): a page that does not fit loses its oldest rows,
      // and `capped` then stops further loads, so the stale cursor is never used.
      setRuns(prev => appendBounded(prev, r.items, LIVE_RUNS_MAX).items);
      setNextCursor(r.next_cursor);
      setHasMore(r.next_cursor !== null);
      // A retried page that answered ends the failure it reported. A failed refresh
      // cannot be hidden here: it clears the cursor, so no load-more runs after one.
      setError(null);
    } catch (e) {
      if (mine === generation.current) {
        if (isRefusal(e)) refuse(e.message);
        else setError((e as Error).message);
      }
    } finally {
      setLoadingMore(false);
    }
  }, [nextCursor, loadingMore, capped, query, refuse]);

  useEffect(() => { refresh(); }, [refresh, refreshTick]);
  // Keep ref current so the SSE callback (captured once) always calls the latest prop
  useEffect(() => { onCountChangeRef.current = onCountChange; }, [onCountChange]);

  // Pushed runs under an applied query: one timer, one request at a time.
  const syncTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const syncing = useRef(false);
  const syncAgain = useRef(false);
  const syncBroke = useRef(false);
  const scheduleSync = useCallback(() => {
    if (syncing.current) { syncAgain.current = true; return; }
    if (syncTimer.current) return;
    syncTimer.current = setTimeout(async () => {
      syncTimer.current = null;
      syncing.current = true;
      const mine = generation.current;
      try {
        const r = await api.searchRuns(queryRef.current);
        if (mine !== generation.current || refusedRef.current) return;
        const listed = new Set((runsRef.current ?? []).map(x => x.run_id));
        // A full page with nothing already listed: more matched than it holds.
        if (r.next_cursor !== null && !r.items.some(x => listed.has(x.run_id))) {
          void refreshRef.current();
          return;
        }
        setRuns(prev => [...r.items].reverse().reduce(
          (list, run) => prependBounded(list, run, LIVE_RUNS_MAX, x => x.run_id, selectedRef.current),
          prev ?? [],
        ));
        totalApproxRef.current = r.total_approx;
        setTotalApprox(r.total_approx);
        setTruncation(r.truncation ?? null);
        partialRef.current = Boolean(r.truncation);
        if (!r.truncation) onCountChangeRef.current?.(r.total_approx);
        // Only now is the list current; `synced` also clears this query's own earlier failure.
        dispatchLive({ type: syncBroke.current ? 'synced' : 'stream-message', at: Date.now() });
        syncBroke.current = false;
      } catch (e) {
        if (mine !== generation.current) return;
        if (isRefusal(e)) refuseRef.current(e.message);
        else {
          syncBroke.current = true;
          dispatchLive({ type: 'sync-failed', at: Date.now() });
        }
      } finally {
        syncing.current = false;
        if (syncAgain.current) { syncAgain.current = false; scheduleSync(); }
      }
    }, LIVE_QUERY_SYNC_MS);
  }, [dispatchLive]);

  // SSE live stream — prepend newly-captured runs (B-3), bounded to LIVE_RUNS_MAX
  // (the oldest drop off the tail). The managed stream reconnects with jittered
  // backoff; an open after a gap reloads the list, because the stream does not
  // replay the runs it missed, and the freshness tracker says "refreshing…" until then.
  // A refused handshake (HTTP 403) drops the list once, when the refusal starts;
  // the stream keeps retrying, and its next open reloads the list.
  const refuseRef = useRef(refuse);
  useEffect(() => { refuseRef.current = refuse; }, [refuse]);
  useEffect(() => {
    let streamRefused: string | null = null;
    const handle = openManagedRunStream(
      (newRun) => {
        if (refusedRef.current) return; // refused: nothing may be shown until a load succeeds
        const { q, status, since: from, until: to } = queryRef.current;
        if (q || status || from || to) { scheduleSync(); return; }
        setRuns(prev => prependBounded(prev, newRun, LIVE_RUNS_MAX, r => r.run_id, selectedRef.current));
        dispatchLive({ type: 'stream-message', at: Date.now() });
        const next = totalApproxRef.current + 1;
        totalApproxRef.current = next;
        setTotalApprox(next);
        if (!partialRef.current) onCountChangeRef.current?.(next);
      },
      (connected, status) => {
        setLiveConnected(connected);
        setLiveNotice(status?.unsupported ? LIVE_UPDATES_UNSUPPORTED : null);
        const reason = status?.refused ?? null;
        const refusedNow = reason !== null && reason !== streamRefused;
        streamRefused = reason;
        if (refusedNow) {
          refuseRef.current(reason);
          return;
        }
        const at = Date.now();
        if (connected) {
          const reconnected = Boolean(status?.reconnected);
          dispatchLive({ type: 'stream-open', at, reconnected });
          if (reconnected) void refreshRef.current();
        } else {
          dispatchLive({ type: 'stream-down', at });
        }
      },
    );
    sseRef.current = handle;
    return () => {
      handle.close();
      setLiveConnected(false);
      if (syncTimer.current) { clearTimeout(syncTimer.current); syncTimer.current = null; }
      syncAgain.current = false;
    };
  // only open once; don't re-open on filter changes
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Fetch per-run cost summary whenever the run list changes: only ids not yet
  // asked about (plus running runs), in batches the server accepts (100 ids each).
  // Degrades silently when ClickHouse is absent (endpoint returns {costs:{}}).
  useEffect(() => {
    if (!runs || runs.length === 0) return;
    if (!getConnection().token) return;
    const keep = runs.map(r => r.run_id);
    const listed = new Set(keep);
    for (const id of costAskedRef.current) if (!listed.has(id)) costAskedRef.current.delete(id);
    const wanted = costIdsToFetch(runs, costAskedRef.current);
    let cancelled = false;
    for (const batch of chunk(wanted, COST_SUMMARY_BATCH)) {
      authedFetch(`/api/runs/cost-summary?run_ids=${encodeURIComponent(batch.join(','))}`)
        .then(res => res.ok ? res.json() : null)
        .then((data: { costs?: Record<string, RunCostEntry> } | null) => {
          if (cancelled || data === null) return; // a superseded effect re-asks these ids
          for (const id of batch) costAskedRef.current.add(id);
          if (data.costs && Object.keys(data.costs).length > 0) {
            // Keep cost entries only for runs still in the (bounded) list.
            setCostMap(prev => pruneRecord({ ...prev, ...data.costs }, keep));
          }
        })
        .catch(() => { /* ClickHouse absent — degrade silently */ });
    }
    return () => { cancelled = true; };
  }, [runs]);

  return {
    runs, setRuns, error, refusal, settled: answered === query, totalApprox,
    // At the cap there is no further page to load: the UI says "showing the latest N".
    hasMore: hasMore && !capped,
    loadingMore, liveConnected, liveNotice, liveTracker, capped, listMax: LIVE_RUNS_MAX,
    costMap, refresh, loadMore, truncation,
  };
}
