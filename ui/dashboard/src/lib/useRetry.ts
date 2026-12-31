/**
 * The retry of a read that an effect repeats. `attempt` goes in the effect's dependencies
 * and `settled` ends its promise chain, so that the Retry button knows when the read ended.
 */
import { useCallback, useState } from 'react';

export function useRetry() {
  const [attempt, setAttempt] = useState(0);
  const [retrying, setRetrying] = useState(false);
  /** Read again without anybody having pressed Retry. */
  const again = useCallback(() => setAttempt((n) => n + 1), []);
  const retry = useCallback(() => { setRetrying(true); again(); }, [again]);
  const settled = useCallback(() => setRetrying(false), []);
  return { attempt, retrying, again, retry, settled };
}
