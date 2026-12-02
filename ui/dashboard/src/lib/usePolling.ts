import { useEffect, useRef } from 'react';
import { nextPollDelay } from './pollFreshness';

export interface PollingOptions {
  /** Injectable jitter source for the failure backoff (tests). */
  random?: () => number;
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
 *   normal interval on the next success. A `fn` that returns nothing is polled
 *   at the plain interval, as before.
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
        (result as Promise<unknown>).then(
          () => { failures = 0; },
          () => { failures += 1; },
        ).finally(() => {
          inFlight = false;
          schedule();
        });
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
