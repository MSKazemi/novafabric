/** True for the error a cancelled `fetch` (or an aborted signal-aware read) rejects with. */
export function isAbortError(e: unknown): boolean {
  return typeof e === 'object' && e !== null && (e as { name?: unknown }).name === 'AbortError';
}
