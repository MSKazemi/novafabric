/**
 * A polled read with honest freshness: loads `fetcher` on mount, re-polls it
 * every `intervalMs` through `usePolling` (paused while the tab is hidden or the
 * browser is offline, backing off after failures), and tracks a `PollTracker`
 * so `PollFreshnessIndicator` can say "live", "update failed — showing data
 * from 14:05", "paused — …", "offline — …" or "not updated since …".
 *
 * The last good `data` stays visible after a failed refresh (a transient error
 * must not blank a table), and the tracker labels it as not current. Never two
 * requests in flight: a manual `refresh()` during a poll joins the running one,
 * so an older response can never overwrite a newer one.
 *
 * `enabled = false` (the user paused auto-refresh) stops the polling but keeps
 * the data and `refresh()`; switching back on refreshes at once.
 */
import { useCallback, useEffect, useReducer, useRef, useState } from 'react';
import { usePolling, type PollingOptions } from './usePolling';
import { INITIAL_POLL_TRACKER, reducePoll, type PollTracker } from './pollFreshness';

export interface LivePollState<T> {
  data: T | null;
  /** Message of the last failed refresh; cleared by the next success. */
  error: string | null;
  /** A refresh is in flight. */
  loading: boolean;
  tracker: PollTracker;
  /** Refresh now. Resolves when done; never rejects (the failure is in `error`). */
  refresh: () => Promise<void>;
}

function initialTracker(paused: boolean): PollTracker {
  const offline = typeof navigator !== 'undefined' && navigator.onLine === false;
  return { ...INITIAL_POLL_TRACKER, browserOffline: offline, paused };
}

export function useLivePoll<T>(
  fetcher: () => Promise<T>,
  intervalMs: number,
  enabled = true,
  opts: PollingOptions = {},
): LivePollState<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tracker, dispatch] = useReducer(reducePoll, !enabled, initialTracker);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;
  const inFlight = useRef<Promise<void> | null>(null);
  const mounted = useRef(true);

  // One request at a time. Rejects on failure so usePolling can back off.
  const run = useCallback((): Promise<void> => {
    if (inFlight.current) return inFlight.current;
    dispatch({ type: 'poll-started' });
    const p = fetcherRef.current().then(
      (result) => {
        if (!mounted.current) return;
        setData(result);
        setError(null);
        dispatch({ type: 'poll-ok', at: Date.now() });
      },
      (e: unknown) => {
        if (mounted.current) {
          setError(e instanceof Error ? e.message : String(e));
          dispatch({ type: 'poll-failed', at: Date.now() });
        }
        throw e;
      },
    ).finally(() => {
      inFlight.current = null;
    });
    inFlight.current = p;
    return p;
  }, []);

  const refresh = useCallback(() => run().catch(() => undefined), [run]);

  useEffect(() => {
    mounted.current = true;
    void refresh();
    return () => { mounted.current = false; };
  }, [refresh]);

  // Pause / resume. Resuming refreshes at once: the data may be old by now.
  const wasEnabled = useRef(enabled);
  useEffect(() => {
    dispatch({ type: enabled ? 'resumed' : 'paused' });
    if (enabled && !wasEnabled.current) void refresh();
    wasEnabled.current = enabled;
  }, [enabled, refresh]);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const onOffline = () => dispatch({ type: 'browser-offline' });
    const onOnline = () => dispatch({ type: 'browser-online' });
    window.addEventListener('offline', onOffline);
    window.addEventListener('online', onOnline);
    return () => {
      window.removeEventListener('offline', onOffline);
      window.removeEventListener('online', onOnline);
    };
  }, []);

  usePolling(run, intervalMs, enabled, opts);

  return { data, error, loading: tracker.inFlight, tracker, refresh };
}
