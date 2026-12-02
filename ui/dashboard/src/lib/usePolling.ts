import { useEffect, useRef } from 'react';
import { nextPollDelay } from './pollFreshness';

export interface PollingOptions {
  /** Injectable jitter source for the failure backoff (tests). */
  random?: () => number;
}

/** Shortest per-call deadline (ms); the deadline is max(interval, this). */
export const POLL_DEADLINE_MIN_MS = 30_000;

/**
 * How long one polled call may take before it counts as failed: the poll
 * interval, but at least `POLL_DEADLINE_MIN_MS`. Without a deadline, one request
 * that never answers would stop polling for good.
 */
export function pollDeadlineMs(intervalMs: number): number {
  return Math.max(intervalMs, POLL_DEADLINE_MIN_MS);
}

/**
 * Visibility- and network-aware polling.
 *
 * Calls `fn` every `intervalMs`, but:
 *
 * - PAUSES while the browser tab is hidden (Page Visibility API) and fires `fn`
 *   immediately when the tab becomes visible again, so background tabs do not
 *   hammer the server with full-table queries;
 * - PAUSES while the browser reports no network (`navigator.onLine === false`)
 *   and fires immediately on its `online` event;
 * - when `fn` returns a promise, waits for it before scheduling the next call
 *   (never two calls in flight), and after a REJECTED promise backs off with
 *   capped, jittered exponential delays (`nextPollDelay`), resetting to the
 *   normal interval on the next success. A promise still pending after
 *   `pollDeadlineMs(intervalMs)` counts as a failure too, so a request that
 *   never answers cannot stop polling. A `fn` that returns nothing (or a
 *   promise that always resolves) is polled at the plain interval.
 *
 * Pass `enabled=false` to stop polling entirely.
 */
export function usePolling(
  fn: () => void | Promise<unknown>,
  intervalMs: number,
  enabled = true,
  opts: PollingOptions = {},
): void {
  const saved = useRef(fn);
  saved.current = fn;
  const randomRef = useRef(opts.random);
  randomRef.current = opts.random;

  useEffect(() => {
    if (!enabled || intervalMs <= 0) return;

    let timer: ReturnType<typeof setTimeout> | null = null;
    let inFlight = false;
    let failures = 0;
    let disposed = false;

    const hidden = () => typeof document !== 'undefined' && document.hidden;
    const offline = () => typeof navigator !== 'undefined' && navigator.onLine === false;
    const canRun = () => !hidden() && !offline();

    const clear = () => {
      if (timer != null) {
        clearTimeout(timer);
        timer = null;
      }
    };

    const schedule = () => {
      clear();
      if (disposed || !canRun()) return; // resumed by visibilitychange / online
      timer = setTimeout(tick, nextPollDelay(failures, intervalMs, randomRef.current));
    };

    function tick(): void {
      timer = null;
      if (disposed || inFlight) return;
      if (!canRun()) return;
      let result: void | Promise<unknown>;
      try {
        result = saved.current();
      } catch {
        failures += 1;
        schedule();
        return;
      }
      if (result && typeof (result as Promise<unknown>).then === 'function') {
        inFlight = true;
        let settled = false;
        const settle = (ok: boolean) => {
          if (settled) return;
          settled = true;
          clearTimeout(deadline);
          failures = ok ? 0 : failures + 1;
          inFlight = false;
          schedule();
        };
        // A call that never answers is a failure: back off and keep polling.
        const deadline = setTimeout(() => settle(false), pollDeadlineMs(intervalMs));
        (result as Promise<unknown>).then(() => settle(true), () => settle(false));
        return;
      }
      failures = 0;
      schedule();
    }

    const resumeNow = () => {
      if (disposed || !canRun()) {
        clear();
        return;
      }
      clear();
      tick(); // refresh immediately on return, then resume
    };

    const onVisibility = () => {
      if (hidden()) clear();
      else resumeNow();
    };
    const onOffline = () => clear();

    schedule();
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', onVisibility);
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('online', resumeNow);
      window.addEventListener('offline', onOffline);
    }

    return () => {
      disposed = true;
      clear();
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', onVisibility);
      }
      if (typeof window !== 'undefined') {
        window.removeEventListener('online', resumeNow);
        window.removeEventListener('offline', onOffline);
      }
    };
  }, [intervalMs, enabled]);
}
