/**
 * Whether `nova serve` still answers, for the top bar's connection indicator.
 *
 * Connecting proves the server was there once; nothing else on most tabs holds a
 * connection open, so `/api/health` is asked while the tab is visible (a failing
 * server is asked less often, see `usePolling`).
 */
import { useEffect, useState } from 'react';

import { ping } from './api';
import { usePolling } from './usePolling';

export const HEALTH_POLL_MS = 10_000;

/** `base` is null while not connected: nothing is polled. */
export function useServerReachable(base: string | null): boolean {
  const [reachable, setReachable] = useState(true);
  useEffect(() => { setReachable(true); }, [base]);
  usePolling(
    () => ping(base as string).then(
      () => setReachable(true),
      (e: unknown) => {
        setReachable(false);
        throw e; // lets usePolling back off
      },
    ),
    HEALTH_POLL_MS,
    base !== null,
  );
  return reachable;
}
