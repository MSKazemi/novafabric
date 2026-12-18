/**
 * A request the server is too busy for is asked again (issue #270): the answer
 * is 503 with `Retry-After`, as `GET /api/diff` gives when the server is already
 * running as many comparisons as it answers at once.
 */

/** How often one request is asked before the server's refusal is shown. */
export const BUSY_ATTEMPTS = 24;
const MAX_WAIT_S = 30;

/**
 * Run *ask* until the server is not busy, waiting as long as it says between
 * attempts. Any other failure is thrown at once, and so is the refusal once
 * *stillWanted* says nobody waits for the answer.
 */
export async function askWhenFree<T>(ask: () => Promise<T>, stillWanted: () => boolean): Promise<T> {
  for (let attempt = 1; ; attempt++) {
    try {
      return await ask();
    } catch (e) {
      const { status, retryAfterS } = (e ?? {}) as { status?: number; retryAfterS?: number };
      if (status !== 503 || retryAfterS === undefined || attempt >= BUSY_ATTEMPTS) throw e;
      const waitS = Math.min(Math.max(retryAfterS, 1), MAX_WAIT_S);
      await new Promise(resolve => setTimeout(resolve, waitS * 1000));
      if (!stillWanted()) throw e;
    }
  }
}
