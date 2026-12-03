/**
 * A polled read with honest freshness: loads `fetcher` on mount, re-polls it
 * every `intervalMs` through `usePolling` (paused while the tab is hidden or the
 * browser is offline, backing off after failures), and tracks a `PollTracker`
 * so `PollFreshnessIndicator` can say "live", "update failed — showing data
 * from 14:05", "paused — …", "offline — …" or "not updated since …".
 *
 * The last good `data` stays visible after a failed refresh (a transient error
 * must not blank a table), and the tracker labels it as not current. The one
 * exception is a refusal: a `ServeApiError` with status 403 means the token may
 * no longer read this panel, so `data` is cleared and `refusal` holds the
 * server's reason (the panel shows the refusal instead of rows it should no
 * longer display). Any later outcome clears `refusal`; data cleared by a
 * refusal comes back only with a success. A 401
 * ends the session in `api.ts` before it gets here; network errors, timeouts
 * and 5xx keep the stale data, labelled.
 *
 * Every attempt has a deadline (`pollDeadlineMs(intervalMs)`): an attempt still
 * pending then counts as failed (backoff applies, polling goes on) and its
 * `AbortSignal` is aborted, for fetchers that accept one. A poll tick while an
 * attempt runs joins it; a manual `refresh()` ("Retry now") starts a fresh
 * attempt and supersedes the running one. Only the newest attempt may update
 * state, so an older response can never overwrite a newer one.
 *
 * `enabled = false` (the user paused auto-refresh) stops the polling but keeps
 * the data and `refresh()`; switching back on refreshes at once.
 */
import { useCallback, useEffect, useReducer, useRef, useState } from 'react';
import { pollDeadlineMs, usePolling, type PollingOptions } from './usePolling';
import { INITIAL_POLL_TRACKER, reducePoll, type PollTracker } from './pollFreshness';
import { ServeApiError } from './api';

/** A refusal (HTTP 403): the held data must go, not stay on screen as "stale". */
export function isRefusal(e: unknown): boolean {
  return e instanceof ServeApiError && e.status === 403;
}

export interface LivePollState<T> {
  data: T | null;
  /** Message of the last failed refresh; cleared by the next success. */
  error: string | null;
  /** A refresh is in flight. */
  loading: boolean;
  /**
   * The server's reason when the LAST refresh was refused (HTTP 403); `data`
   * was cleared. Set only by a 403; any other outcome (success, network error,
   * timeout, 5xx) clears it, so it never names the wrong cause.
   */
  refusal: string | null;
  tracker: PollTracker;
  /**
   * Start a fresh attempt now (superseding one in flight). Resolves when done;
   * never rejects (the failure is in `error`).
   */
  refresh: () => Promise<void>;
}

function initialTracker(paused: boolean): PollTracker {
  const offline = typeof navigator !== 'undefined' && navigator.onLine === false;
  return { ...INITIAL_POLL_TRACKER, browserOffline: offline, paused };
}

export function useLivePoll<T>(
  fetcher: (signal: AbortSignal) => Promise<T>,
  intervalMs: number,
  enabled = true,
  opts: PollingOptions = {},
): LivePollState<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refusal, setRefusal] = useState<string | null>(null);
  const [tracker, dispatch] = useReducer(reducePoll, !enabled, initialTracker);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;
  const inFlight = useRef<Promise<void> | null>(null);
  const attempt = useRef<{ id: number; abort: AbortController } | null>(null);
  const attemptSeq = useRef(0);
  const mounted = useRef(true);
  const intervalRef = useRef(intervalMs);
  intervalRef.current = intervalMs;

  /**
   * One attempt with a deadline. `fresh` supersedes a running attempt (manual
   * refresh); otherwise a running attempt is joined (poll tick). Rejects on
   * failure or timeout so usePolling can back off.
   */
  const start = useCallback((fresh: boolean): Promise<void> => {
    if (inFlight.current && !fresh) return inFlight.current;
    attempt.current?.abort.abort();
    const id = ++attemptSeq.current;
    const abort = new AbortController();
    attempt.current = { id, abort };
    const isCurrent = () => mounted.current && attempt.current?.id === id;
    // A superseded attempt hands its caller the newer attempt's outcome, so a
    // poll tick waiting on it does not count a manual retry as a failure.
    const newer = (): Promise<void> | null =>
      mounted.current && attempt.current !== null && attempt.current.id !== id ? inFlight.current : null;
    dispatch({ type: 'poll-started' });

    let timer: ReturnType<typeof setTimeout> | undefined;
    const deadlineMs = pollDeadlineMs(intervalRef.current);
    const deadline = new Promise<never>((_, reject) => {
      timer = setTimeout(() => {
        abort.abort();
        reject(new Error(`no answer within ${Math.round(deadlineMs / 1000)} s`));
      }, deadlineMs);
    });

    const p = Promise.race([fetcherRef.current(abort.signal), deadline]).then(
      (result): Promise<void> | void => {
        if (!isCurrent()) return newer() ?? undefined;
        setData(result);
        setError(null);
        setRefusal(null);
        dispatch({ type: 'poll-ok', at: Date.now() });
      },
      (e: unknown): Promise<void> => {
        if (!isCurrent()) {
          const next = newer();
          if (next) return next;
          throw e;
        }
        const message = e instanceof Error ? e.message : String(e);
        setError(message);
        if (isRefusal(e)) {
          setData(null);
          setRefusal(message);
          dispatch({ type: 'poll-refused', at: Date.now() });
        } else {
          setRefusal(null);
          dispatch({ type: 'poll-failed', at: Date.now() });
        }
        throw e;
      },
    ).finally(() => {
      clearTimeout(timer);
      if (attempt.current?.id === id) {
        attempt.current = null;
        inFlight.current = null;
      }
    });
    inFlight.current = p;
    return p;
  }, []);

  const run = useCallback(() => start(false), [start]);
  const refresh = useCallback(() => start(true).catch(() => undefined), [start]);
  const join = useCallback(() => start(false).catch(() => undefined), [start]);

  useEffect(() => {
    mounted.current = true;
    void join();
    return () => {
      mounted.current = false;
      attempt.current?.abort.abort();
      // A remount (React StrictMode) must start afresh, not join the aborted attempt.
      attempt.current = null;
      inFlight.current = null;
    };
  }, [join]);

  // Pause / resume. Resuming refreshes at once: the data may be old by now.
  const wasEnabled = useRef(enabled);
  useEffect(() => {
    dispatch({ type: enabled ? 'resumed' : 'paused' });
    if (enabled && !wasEnabled.current) void join();
    wasEnabled.current = enabled;
  }, [enabled, join]);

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

  return { data, error, loading: tracker.inFlight, refusal, tracker, refresh };
}
