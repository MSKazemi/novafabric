/**
 * What a server outage does to a read a panel is already showing.
 *
 * `serverReachable` is the dashboard's own health check (`useServerReachable`). While it is false
 * the panel cannot call its data current. When the server is back, `reload` runs once, and the
 * data stays `outdated` until a read answers (`answered()`): coming back proves nothing about it.
 */
import { useCallback, useEffect, useRef, useState } from 'react';

export function useOutage(serverReachable: boolean, reload: () => void) {
  const [outdated, setOutdated] = useState(false);
  const wasDown = useRef(false);
  const reloadRef = useRef(reload);
  reloadRef.current = reload;
  useEffect(() => {
    if (!serverReachable) {
      wasDown.current = true;
      setOutdated(true);
    } else if (wasDown.current) {
      wasDown.current = false;
      setOutdated(true);
      reloadRef.current();
    }
  }, [serverReachable]);
  const answered = useCallback(() => setOutdated(false), []);
  return { outdated: outdated || !serverReachable, answered };
}

/**
 * Answers in the order their reads were started: `take()` marks a read, and the function it returns
 * is false once a later read has already answered, so a late answer cannot replace a newer one.
 * Unlike "only the newest read counts", a poll that is slower than its interval still updates.
 */
export function useAnswerOrder() {
  const started = useRef(0);
  const answered = useRef(0);
  return useCallback(() => {
    const mine = ++started.current;
    return () => {
      if (mine < answered.current) return false;
      answered.current = mine;
      return true;
    };
  }, []);
}
