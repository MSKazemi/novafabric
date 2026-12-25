/**
 * Unified async-read hook — the read-side twin of useMutation.
 *
 * Wraps any `api.*` read with loading/error/data state, in-flight ticket
 * guarding (a superseded response never clobbers newer state), and optional
 * integration with the dashboard's global refresh tick.
 *
 * `fn` receives an `AbortSignal` (optional to use). The previous request is
 * aborted when the deps change, on reload and on unmount; an aborted request
 * never sets `error`, and the ticket guard still drops a late response from a
 * `fn` that ignores the signal.
 *
 * Usage:
 *   const runs = useQuery(() => api.listRuns({ limit: 100 }), [refreshTick]);
 *   if (runs.error) return <ErrorBox message={runs.error} onRetry={runs.reload} />;
 *
 * A failed load keeps the last good `data` (a transient error must not blank a
 * panel). The exception is a refusal (HTTP 401 or 403, `isRefusal`): the token may no
 * longer read this panel, so `data` is cleared, `refusal` holds the server's
 * reason and `error` the shared refusal wording (`refusalText`), so a caller
 * that renders `error` shows the refusal without knowing about it. The next
 * success (a reload, the refresh tick) restores the data and clears `refusal`;
 * any other failure clears it too. A 401 ends the session in `api.ts`; network
 * errors and 5xx keep the stale data.
 */
import { useCallback, useEffect, useRef, useState, type DependencyList } from 'react';
import { isAbortError } from './abort';
import { isRefusal, refusalText } from './freshness';

export interface QueryState<T> {
  data: T | null;
  loading: boolean;
  error: string | null;
  /**
   * The server's reason when the last load was refused (HTTP 401 or 403); `data` was
   * cleared and `error` carries the refusal wording. Null after any other outcome.
   */
  refusal: string | null;
  /** Re-run the query (keeps current data visible while reloading). */
  reload: () => void;
}

export function useQuery<T>(fn: (signal: AbortSignal) => Promise<T>, deps: DependencyList = []): QueryState<T> {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refusal, setRefusal] = useState<string | null>(null);
  const inflight = useRef(0);
  const [tick, setTick] = useState(0);

  // The caller's fn is intentionally captured fresh each run; deps control when.
  const fnRef = useRef(fn);
  fnRef.current = fn;

  useEffect(() => {
    const ticket = ++inflight.current;
    let cancelled = false;
    setLoading(true);
    setError(null);
    const controller = new AbortController();
    fnRef.current(controller.signal).then(
      (result) => {
        if (cancelled || ticket !== inflight.current) return;
        setData(result);
        setRefusal(null);
        setLoading(false);
      },
      (e: unknown) => {
        // A cancelled read (unmount, new key, reload) is never an error state.
        if (cancelled || ticket !== inflight.current || (controller.signal.aborted && isAbortError(e))) return;
        const message = e instanceof Error ? e.message : String(e);
        if (isRefusal(e)) {
          setData(null);
          setRefusal(message);
          setError(refusalText(message));
        } else {
          setRefusal(null);
          setError(message);
        }
        setLoading(false);
      },
    );
    return () => {
      cancelled = true;
      controller.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);

  const reload = useCallback(() => setTick((t) => t + 1), []);

  return { data, loading, error, refusal, reload };
}
